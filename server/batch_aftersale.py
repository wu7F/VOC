# -*- coding: utf-8 -*-
"""只读批次售后率看板的数据读取和归属计算。"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from . import adapters, feishu, bitable_board, component_sales, wayfair_pairing
from .sales_lock import try_lock

TAIPEI = ZoneInfo("Asia/Taipei")
ORDER_WIKI = "https://oms7tcl6bo.feishu.cn/wiki/EGDFwkW3nimA1KkT5xxcS3d1n9c?sheet=SgTdu"
LOG_WIKI = "https://oms7tcl6bo.feishu.cn/wiki/SDh4wQwN6i1VVkkB5jZczpTZnQd"
AFTERSALE_BASE_TOKEN = "EmsLbLeKSasY4ZsXhYocpwaInKj"
WAYFAIR_SALES_TABLE_ID = "tblqdIy1im66p76r"
WAYFAIR_PLATFORM = "wayfairnew"
AFTERSALE_SHEET_TITLE = "售后订单"  # Used by the legacy offline compatibility reader only.
AFTERSALE_TABLES = (
    ("amazon_1", "tblxsG5v24ohZyF7", "日期", ("SKU", "易仓sku")),
    ("amazon_2", "tblPYPZnDP06szoy", "日期", ("SKU", "易仓sku")),
    ("wayfair", "tbleZkN9hVYq48g0", "客诉产生时间", ("SKU",)),
)
LOG_SHEET_ID = "1e1c77"
SHIPMENT_SHEETS = (
    "https://oms7tcl6bo.feishu.cn/sheets/IyRFsgYxShYBHEtwatocEvLGnad?sheet=7256ef",
    "https://oms7tcl6bo.feishu.cn/sheets/IyRFsgYxShYBHEtwatocEvLGnad?sheet=lNhv04",
    "https://oms7tcl6bo.feishu.cn/sheets/IyRFsgYxShYBHEtwatocEvLGnad?sheet=YNNCUI",
)
SPECIAL_POS = {"ZJ2026-4-1", "ZN2026-7-6"}
# Keep each Sheets v2 values response comfortably below Feishu's 10 MiB limit.
# The largest source has 30 columns; a 2,000-row chunk was sized from the
# exported snapshot's observed bytes per row and reduces historical reads to
# about 40 requests. An all-empty chunk after populated rows ends the scan.
READ_CHUNK_ROWS = 2000
REQUEST_INTERVAL_SECONDS = 0.5
REFRESH_TIMEOUT_SECONDS = 15 * 60
RESULT_FILENAME = "batch_aftersale_result.json"
STATUS_FILENAME = "batch_aftersale_refresh_status.json"
_TASK_STATE_LOCK = threading.Lock()
_TASK_LOCK_NAME = "batch-aftersale-refresh"
_REQUEST_PACE_LOCK = threading.Lock()
_LAST_VALUE_REQUEST = 0.0

ORDER_COLUMNS = ("订单号", "warehouse_order_code", "销售SKU", "数据日期", "系统创建时间", "平台")
LOG_COLUMNS = ("application_code", "ref_no", "receiving_code", "ibl_quantity_change",
               "数据日期", "ibl_add_time", "warehouse_desc", "warehouse_id", "product_barcode")
AFTERSALE_COLUMNS = ("订单号", "售后日期", "SKU", "易仓sku", "来源表")


class _RefreshProgress:
    def __init__(self, data_dir: Path, job_id: str, started_at: str):
        self.data_dir = data_dir
        self.job_id = job_id
        self.started_at = started_at
        self.started_monotonic = time.monotonic()
        self.deadline = self.started_monotonic + REFRESH_TIMEOUT_SECONDS
        self.requests_sent = 0
        self.step = "准备读取"
        self.lock = threading.Lock()

    def elapsed_seconds(self) -> float:
        return round(time.monotonic() - self.started_monotonic, 1)

    def check_deadline(self) -> None:
        if time.monotonic() >= self.deadline:
            raise TimeoutError(f"后台读取超过 {REFRESH_TIMEOUT_SECONDS // 60} 分钟，已中止。")

    def deadline_reached(self) -> bool:
        return time.monotonic() >= self.deadline

    def _write_running(self) -> None:
        _atomic_json_write(_status_file(self.data_dir), {
            "ok": True, "state": "running", "message": "读取中。",
            "job_id": self.job_id, "started_at": self.started_at,
            "step": self.step, "requests_sent": self.requests_sent,
            "elapsed_seconds": self.elapsed_seconds(),
        })

    def set_step(self, step: str) -> None:
        with self.lock:
            self.check_deadline()
            self.step = step
            self._write_running()

    def before_http_request(self) -> float:
        with self.lock:
            self.check_deadline()
            self.requests_sent += 1
            self._write_running()
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"后台读取超过 {REFRESH_TIMEOUT_SECONDS // 60} 分钟，已中止。")
            return remaining

    def final_fields(self) -> dict:
        return {"job_id": self.job_id, "started_at": self.started_at,
                "step": self.step, "requests_sent": self.requests_sent,
                "elapsed_seconds": self.elapsed_seconds()}


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _optional_sku_display_names(token: str, app_id: str, app_secret: str) -> dict[str, str]:
    """Read authoritative total-sheet names plus pairing-table gap fills.

    Read errors intentionally propagate: refresh must retain its last successful
    snapshot instead of silently replacing these labels with an older source.
    """
    paired, _pairing_diagnostics, _total_rows, _pair_rows = wayfair_pairing.fetch_pair_records(
        token, app_id, app_secret)
    names = {}
    for rec in paired:
        fields = rec.get("fields") or {}
        sku = _text(fields.get("易仓SKU"))
        name = _text(fields.get("SKU中文名称"))
        if sku and name:
            names[sku] = name
    for component, canonical in component_sales.COMPONENT_ALIASES.items():
        if not names.get(canonical) and names.get(component):
            names[canonical] = names[component]
    return names


def _read_sku_display_names(token: str, app_id: str, app_secret: str) -> tuple[dict[str, str], str | None]:
    """Best-effort display labels must not block batch refresh."""
    try:
        return _optional_sku_display_names(token, app_id, app_secret), None
    except Exception:
        return {}, "SKU 名称读取失败"


def _canonical_component_sku(sku: str) -> str:
    return component_sales.COMPONENT_ALIASES.get(sku, sku)


def _attach_sku_display_names(view: dict, names: dict[str, str]) -> None:
    for row in view.get("batches", []):
        row["display_name"] = names.get(_text(row.get("product_sku")), "")


def _date(value) -> str:
    raw = _text(value)
    if not raw:
        return ""
    try:
        # Date-only cells are interpreted as local Taipei dates. Timestamps with an
        # explicit zone are converted before taking their calendar day.
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo:
            return parsed.astimezone(TAIPEI).date().isoformat()
        return parsed.date().isoformat()
    except ValueError:
        try:
            return date.fromisoformat(raw[:10]).isoformat()
        except ValueError:
            return ""


def _row_date(row: dict, *keys: str) -> str:
    for key in keys:
        value = _date(row.get(key))
        if value:
            return value
    return ""


def _spreadsheet_from_wiki(wiki_token: str, app_id: str, app_secret: str) -> str:
    obj_type, obj_token, _title = feishu.resolve_wiki_node(wiki_token, app_id, app_secret)
    if obj_type != "sheet":
        raise feishu.FeishuError("知识库链接没有指向电子表格。")
    return obj_token


def _shape_order_number(value) -> dict | None:
    """Return a masked shape only; never retain or report the source order ID."""
    raw = _text(value)
    if not raw:
        return None
    shape = "".join("#" if ch.isdigit() else "A" if ch.isalpha() else ch for ch in raw)
    return {"length": len(raw), "prefix_pattern": shape[:8]}


def _sample_order_shapes(values, limit: int = 5) -> list[dict]:
    return [shape for shape in (_shape_order_number(value) for value in sorted(values)) if shape][:limit]


def _bitable_value(value) -> str:
    # Feishu text fields can arrive as a string or a list of text fragments.
    if isinstance(value, list):
        return "".join(_text(item.get("text") if isinstance(item, dict) else item) for item in value).strip()
    if isinstance(value, dict):
        return _text(value.get("text") or value.get("value"))
    return _text(value)


def _date_from_bitable(value) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000, tz=TAIPEI).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    raw = _text(value)
    if re.fullmatch(r"\d{12,14}", raw):
        try:
            return datetime.fromtimestamp(int(raw) / 1000, tz=TAIPEI).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    return _date(raw)


def _fetch_aftersale_bitable_table(token: str, table_id: str, label: str,
                                    date_field: str, sku_fields: tuple[str, ...],
                                    progress: _RefreshProgress | None = None) -> tuple[list[dict], dict]:
    """Validate exact 订单号 field and stream pages while projecting away PII."""
    def paced_http(url, *, headers):
        if progress is not None:
            progress.set_step(f"{label} 字段/记录读取")
        _pace_value_request()
        if progress is not None:
            progress.check_deadline()
        return feishu._http_json(url, headers=headers)

    fields = bitable_board.fetch_fields(token, AFTERSALE_BASE_TOKEN, table_id,
                                        http=paced_http, required_fields={"订单号": 1})
    if "订单号" not in fields:
        raise feishu.FeishuError(f"{label}缺少精确字段“订单号”，无法匹配售后订单。")
    available = set(fields)
    projected_fields = [name for name in ("订单号", date_field, *sku_fields) if name in available]
    base = (f"{feishu._OPEN}/bitable/v1/apps/{quote(AFTERSALE_BASE_TOKEN, safe='')}"
            f"/tables/{quote(table_id, safe='')}/records")
    rows, page_token, seen_tokens = [], "", set()
    page_count = 0
    started = time.perf_counter()
    order_numbers = set()
    sample_shapes = []
    while page_count < 401:
        page_count += 1
        if progress is not None:
            progress.set_step(f"{label} {page_count} 页")
        query = {"page_size": 500}
        if page_token:
            query["page_token"] = page_token
        payload = paced_http(base + "?" + urlencode(query),
                              headers={"Authorization": "Bearer " + token})
        data = payload.get("data") or {}
        records = data.get("items") or []
        for record in records:
            source = record.get("fields") if isinstance(record, dict) else None
            source = source if isinstance(source, dict) else {}
            order_no = _bitable_value(source.get("订单号"))
            if order_no:
                order_numbers.add(order_no)
                shape = _shape_order_number(order_no)
                if len(sample_shapes) < 5:
                    sample_shapes.append(shape)
            row = {"订单号": order_no, "售后日期": _date_from_bitable(source.get(date_field)),
                   "SKU": _bitable_value(source.get("SKU")),
                   "易仓sku": _bitable_value(source.get("易仓sku")),
                   "来源表": label}
            # Only these explicitly selected business fields survive; contacts,
            # names, addresses, original text and all other columns are dropped.
            rows.append(row)
        if data.get("has_more") is False:
            break
        next_token = data.get("page_token") or ""
        if not next_token or next_token in seen_tokens:
            raise feishu.FeishuError(f"{label}记录分页令牌缺失或重复，已停止读取。")
        seen_tokens.add(next_token)
        page_token = next_token
    else:
        raise feishu.FeishuError(f"{label}记录分页超过安全上限。")
    return rows, {"records_read": len(rows), "order_number_rows": sum(bool(r["订单号"]) for r in rows),
                  "distinct_order_numbers": len(order_numbers), "sample_shapes": sample_shapes,
                  "parseable_date_rows": sum(bool(r["售后日期"]) for r in rows),
                  "fields_checked": projected_fields, "pages": page_count,
                  "elapsed_seconds": round(time.perf_counter() - started, 3),
                  "order_numbers": order_numbers}


def _fetch_wayfair_sales_order_numbers(token: str,
                                      progress: _RefreshProgress | None = None) -> tuple[set[str], dict]:
    """Read only the Wayfair sales-table order key; drop all unrelated fields."""
    def paced_http(url, *, headers):
        if progress is not None:
            progress.set_step("Wayfair 销量表字段/记录读取")
        _pace_value_request()
        if progress is not None:
            progress.check_deadline()
        return feishu._http_json(url, headers=headers)

    fields = bitable_board.fetch_fields(token, AFTERSALE_BASE_TOKEN,
                                        WAYFAIR_SALES_TABLE_ID, http=paced_http,
                                        required_fields={"订单编号": 1})
    if "订单编号" not in fields:
        raise feishu.FeishuError("Wayfair 销量表缺少精确字段“订单编号”，无法关联售后订单。")
    base = (f"{feishu._OPEN}/bitable/v1/apps/{quote(AFTERSALE_BASE_TOKEN, safe='')}"
            f"/tables/{quote(WAYFAIR_SALES_TABLE_ID, safe='')}/records")
    order_numbers, page_token, seen_tokens = set(), "", set()
    row_count = empty_count = page_count = 0
    sample_shapes = []
    started = time.perf_counter()
    while page_count < 401:
        page_count += 1
        if progress is not None:
            progress.set_step(f"Wayfair 销量表 {page_count} 页")
        query = {"page_size": 500}
        if page_token:
            query["page_token"] = page_token
        payload = paced_http(base + "?" + urlencode(query),
                             headers={"Authorization": "Bearer " + token})
        data = payload.get("data") or {}
        records = data.get("items") or []
        for record in records:
            source = record.get("fields") if isinstance(record, dict) else None
            source = source if isinstance(source, dict) else {}
            order_no = _bitable_value(source.get("订单编号"))
            row_count += 1
            if order_no:
                order_numbers.add(order_no)
                if len(sample_shapes) < 5:
                    sample_shapes.append(_shape_order_number(order_no))
            else:
                empty_count += 1
        if data.get("has_more") is False:
            break
        next_token = data.get("page_token") or ""
        if not next_token or next_token in seen_tokens:
            raise feishu.FeishuError("Wayfair 销量表分页令牌缺失或重复，已停止读取。")
        seen_tokens.add(next_token)
        page_token = next_token
    else:
        raise feishu.FeishuError("Wayfair 销量表分页超过安全上限。")
    return order_numbers, {"records_read": row_count,
                           "order_number_rows": row_count - empty_count,
                           "empty_order_number_rows": empty_count,
                           "distinct_order_numbers": len(order_numbers),
                           "sample_shapes": sample_shapes,
                           "fields_checked": ["订单编号"], "pages": page_count,
                           "elapsed_seconds": round(time.perf_counter() - started, 3)}


def _read_target_sheets(app_id: str, app_secret: str) -> tuple[list[dict], list[dict], list[dict]]:
    """Compatibility helper for offline tests; live refresh uses streaming readers."""
    order_token = _spreadsheet_from_wiki("EGDFwkW3nimA1KkT5xxcS3d1n9c", app_id, app_secret)
    log_token = _spreadsheet_from_wiki("SDh4wQwN6i1VVkkB5jZczpTZnQd", app_id, app_secret)
    token = feishu.get_tenant_token(app_id, app_secret)
    order_sheets = feishu._sheets_of(token, order_token)
    log_sheets = feishu._sheets_of(token, log_token)
    order_sheet = _find_orders_sheet(token, order_token, order_sheets)
    log_sheet = _find_sheet(log_sheets, LOG_SHEET_ID)
    aftersale = next((s for s in order_sheets if s.get("title") == AFTERSALE_SHEET_TITLE), None)
    if not aftersale:
        raise feishu.FeishuError("订单电子表格中找不到“售后订单”工作表。")
    return (_rows_for_sheet(token, order_token, order_sheet),
            _rows_for_sheet(token, log_token, log_sheet),
            _rows_for_sheet(token, order_token, aftersale))


def _find_sheet(sheets: list[dict], sheet_id: str) -> dict:
    matches = [sheet for sheet in sheets if sheet.get("sheet_id") == sheet_id]
    if len(matches) != 1 or matches[0].get("resource_type", "sheet") != "sheet":
        raise feishu.FeishuError("指定的批次售后工作表不存在或不是电子表格。")
    return matches[0]


def _sheet_header(token: str, spreadsheet_token: str, sheet: dict,
                  progress: _RefreshProgress | None = None) -> set[str]:
    """Read a small header probe from one worksheet without retaining row data."""
    props = sheet.get("grid_properties") or {}
    row_count, column_count = props.get("row_count"), props.get("column_count")
    sheet_id = _text(sheet.get("sheet_id"))
    if not sheet_id or type(row_count) is not int or row_count < 1 or type(column_count) is not int or column_count < 1:
        return set()
    end_row = min(row_count, 15)
    range_name = f"{sheet_id}!A1:{_column_name(column_count)}{end_row}"
    if progress is not None:
        progress.set_step(f"检查订单表工作表：{_text(sheet.get('title')) or sheet_id}")
        progress.check_deadline()
    _pace_value_request()
    response = feishu._http_json(
        f"{feishu._OPEN}/sheets/v2/spreadsheets/{spreadsheet_token}/values/{quote(range_name, safe='')}?valueRenderOption=ToString",
        headers={"Authorization": "Bearer " + token})
    values = ((response.get("data") or {}).get("valueRange") or {}).get("values") or []
    if not isinstance(values, list) or not values:
        return set()
    header_index = adapters.find_header_row(values[:15])
    return {str(value).strip() for value in adapters.make_cols(values[header_index]) if str(value).strip()}


def _find_orders_sheet(token: str, spreadsheet_token: str, sheets: list[dict],
                       progress: _RefreshProgress | None = None) -> dict:
    """Choose the actual Eccang orders sheet by its required join-key headers."""
    candidates = [sheet for sheet in sheets
                  if sheet.get("resource_type", "sheet") == "sheet"
                  and (sheet.get("grid_properties") or {}).get("row_count", 0) > 0]
    # Probe the linked tab first, then inspect the rest only if it is not the
    # expected schema. The linked tab can be stale or point at an aftersale tab.
    candidates.sort(key=lambda sheet: sheet.get("sheet_id") != "SgTdu")
    matches = []
    for sheet in candidates:
        headers = _sheet_header(token, spreadsheet_token, sheet, progress)
        if {"订单号", "warehouse_order_code"}.issubset(headers):
            if sheet.get("sheet_id") == "SgTdu":
                return sheet
            matches.append(sheet)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise feishu.FeishuError(
            "易仓订单电子表格中找不到同时包含“订单号”和“warehouse_order_code”列的订单工作表。"
            "为避免把售后工作表当成订单表，已停止读取。")
    ids = ", ".join(_text(sheet.get("sheet_id")) for sheet in matches)
    raise feishu.FeishuError(f"易仓订单电子表格有多个匹配订单工作表（{ids}），请确认工作表。")


def _column_name(index: int) -> str:
    """Convert a one-based column index to Sheets A1 notation."""
    if index < 1:
        raise ValueError("column index must be positive")
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _pace_value_request() -> None:
    """Keep value-range reads spaced even when the next table starts a new iterator."""
    global _LAST_VALUE_REQUEST
    with _REQUEST_PACE_LOCK:
        now = time.monotonic()
        wait = REQUEST_INTERVAL_SECONDS - (now - _LAST_VALUE_REQUEST)
        if _LAST_VALUE_REQUEST and wait > 0:
            time.sleep(wait)
        _LAST_VALUE_REQUEST = time.monotonic()


def _iter_sheet_value_chunks(token: str, spreadsheet_token: str, sheet: dict, *,
                             start_column: int = 1, end_column: int | None = None,
                             stats: dict | None = None,
                             progress: _RefreshProgress | None = None,
                             progress_label: str = "读取表格"):
    props = sheet.get("grid_properties") or {}
    row_count, column_count = props.get("row_count"), props.get("column_count")
    if type(row_count) is not int or row_count < 1 or type(column_count) is not int or column_count < 1:
        raise feishu.FeishuError("批次售后工作表网格信息不完整。")
    end_column = end_column or column_count
    if start_column < 1 or end_column < start_column or end_column > column_count:
        raise feishu.FeishuError("批次售后工作表读取列范围无效。")
    sheet_id = sheet.get("sheet_id") or ""
    first_column_name, end_column_name = _column_name(start_column), _column_name(end_column)
    width = end_column - start_column + 1
    revision = None
    has_seen_data = False
    total_blocks = (row_count + READ_CHUNK_ROWS - 1) // READ_CHUNK_ROWS
    for block_index, start in enumerate(range(1, row_count + 1, READ_CHUNK_ROWS), 1):
        end = min(start + READ_CHUNK_ROWS - 1, row_count)
        range_name = f"{sheet_id}!{first_column_name}{start}:{end_column_name}{end}"
        encoded_range = quote(range_name, safe="")
        if progress is not None:
            progress.set_step(f"{progress_label} {block_index}/{total_blocks} 块")
        _pace_value_request()
        if progress is not None:
            progress.check_deadline()
        response = feishu._http_json(
            "%s/sheets/v2/spreadsheets/%s/values/%s?valueRenderOption=ToString"
            "&dateTimeRenderOption=FormattedString" %
            (feishu._OPEN, spreadsheet_token, encoded_range),
            headers={"Authorization": "Bearer " + token})
        if stats is not None:
            stats["requests"] = stats.get("requests", 0) + 1
        data = response.get("data") or {}
        value_range = data.get("valueRange")
        if not isinstance(value_range, dict) or not isinstance(value_range.get("values", []), list):
            raise feishu.FeishuError(f"批次售后工作表读取响应不完整：{range_name}")
        current_revision = data.get("revision", value_range.get("revision"))
        if current_revision is None:
            raise feishu.FeishuError(f"批次售后工作表读取缺少版本号：{range_name}")
        if revision is not None and current_revision != revision:
            raise feishu.FeishuError("读取过程中批次售后工作表发生变化，请重试。")
        revision = current_revision
        values = value_range.get("values", [])
        expected_rows = end - start + 1
        if not isinstance(values, list) or len(values) > expected_rows:
            raise feishu.FeishuError(f"批次售后工作表分块读取范围不匹配：{range_name}")
        chunk_rows = []
        for row in values:
            if not isinstance(row, list) or len(row) > width:
                raise feishu.FeishuError(f"批次售后工作表分块行格式不匹配：{range_name}")
            chunk_rows.append(list(row) + [""] * (width - len(row)))
        # Sheets omits trailing empty rows from values; restore their positions
        # so subsequent chunks remain aligned and no row range is skipped.
        chunk_rows.extend([[""] * width for _ in range(expected_rows - len(values))])
        chunk_has_data = any(any(_text(cell) for cell in row) for row in chunk_rows)
        if has_seen_data and not chunk_has_data:
            break
        if stats is not None:
            stats["grid_rows_scanned"] = stats.get("grid_rows_scanned", 0) + expected_rows
        if chunk_has_data:
            has_seen_data = True
        yield start, end, chunk_rows


def _sheet_values_chunked(token: str, spreadsheet_token: str, sheet: dict) -> list[list]:
    """Compatibility helper; production consumes each validated chunk immediately."""
    return [row for _start, _end, chunk in _iter_sheet_value_chunks(token, spreadsheet_token, sheet)
            for row in chunk]


def _iter_sheet_column_pair_chunks(token: str, spreadsheet_token: str, sheet: dict,
                                   columns: tuple[int, int] = (3, 37),
                                   stats: dict | None = None,
                                   progress: _RefreshProgress | None = None,
                                   progress_label: str = "出货表"):
    """Read only the two needed shipment columns (PO# C and receipt code AK)."""
    props = sheet.get("grid_properties") or {}
    row_count, column_count = props.get("row_count"), props.get("column_count")
    if type(row_count) is not int or row_count < 1 or type(column_count) is not int or column_count < max(columns):
        raise feishu.FeishuError("出货表网格不包含 C 列和 AK 列。")
    revision = None
    has_seen_data = False
    sheet_id = sheet.get("sheet_id") or ""
    if stats is not None:
        stats.setdefault("requests", 0)
        stats["grid_rows"] = row_count
        stats["grid_columns"] = column_count
        stats["columns_read"] = len(columns)
        stats["grid_rows_scanned"] = 0
    total_blocks = (row_count + READ_CHUNK_ROWS - 1) // READ_CHUNK_ROWS
    for block_index, start in enumerate(range(1, row_count + 1, READ_CHUNK_ROWS), 1):
        end = min(start + READ_CHUNK_ROWS - 1, row_count)
        expected_rows = end - start + 1
        column_values = []
        for column in columns:
            column_name = _column_name(column)
            range_name = f"{sheet_id}!{column_name}{start}:{column_name}{end}"
            if progress is not None:
                progress.set_step(f"{progress_label} {block_index}/{total_blocks} 块 · {column_name}列")
            _pace_value_request()
            if progress is not None:
                progress.check_deadline()
            response = feishu._http_json(
                "%s/sheets/v2/spreadsheets/%s/values/%s?valueRenderOption=ToString"
                "&dateTimeRenderOption=FormattedString" %
                (feishu._OPEN, spreadsheet_token, quote(range_name, safe="")),
                headers={"Authorization": "Bearer " + token})
            if stats is not None:
                stats["requests"] += 1
            data = response.get("data") or {}
            value_range = data.get("valueRange")
            values = value_range.get("values", []) if isinstance(value_range, dict) else None
            if not isinstance(values, list) or len(values) > expected_rows:
                raise feishu.FeishuError(f"出货表分块读取范围不匹配：{range_name}")
            current_revision = data.get("revision", value_range.get("revision"))
            if current_revision is None:
                raise feishu.FeishuError(f"出货表读取缺少版本号：{range_name}")
            if revision is not None and current_revision != revision:
                raise feishu.FeishuError("读取过程中出货表发生变化，请重试。")
            revision = current_revision
            normalized = []
            for row in values:
                if not isinstance(row, list) or len(row) > 1:
                    raise feishu.FeishuError(f"出货表分块列格式不匹配：{range_name}")
                normalized.append(row[0] if row else "")
            normalized.extend([""] * (expected_rows - len(normalized)))
            column_values.append(normalized)
        chunk = [[column_values[0][i], column_values[1][i]] for i in range(expected_rows)]
        chunk_has_data = any(any(adapters.cell_text(cell) for cell in row) for row in chunk)
        if has_seen_data and not chunk_has_data:
            break
        if stats is not None:
            stats["grid_rows_scanned"] += expected_rows
        if chunk_has_data:
            has_seen_data = True
        yield start, end, chunk


def _iter_shipment_detail_chunks(token: str, spreadsheet_token: str, sheet: dict,
                                 stats: dict | None = None,
                                 progress: _RefreshProgress | None = None,
                                 progress_label: str = "出货表"):
    """Read aligned B:C, E and AK ranges: SKU, PO, quantity and receipt code."""
    props = sheet.get("grid_properties") or {}
    row_count, column_count = props.get("row_count"), props.get("column_count")
    if type(row_count) is not int or row_count < 1 or type(column_count) is not int or column_count < 37:
        raise feishu.FeishuError("出货表网格不包含 B、C、E 和 AK 列。")
    revision = None
    seen_data = False
    sheet_id = sheet.get("sheet_id") or ""
    groups = ((2, 3), (5,), (37,))
    if stats is not None:
        stats.update({"requests": 0, "grid_rows": row_count, "grid_columns": column_count,
                      "columns_read": 4, "grid_rows_scanned": 0})
    total_blocks = (row_count + READ_CHUNK_ROWS - 1) // READ_CHUNK_ROWS
    for block_index, start in enumerate(range(1, row_count + 1, READ_CHUNK_ROWS), 1):
        end = min(start + READ_CHUNK_ROWS - 1, row_count)
        expected = end - start + 1
        columns = []
        for group in groups:
            first, last = _column_name(group[0]), _column_name(group[-1])
            range_name = f"{sheet_id}!{first}{start}:{last}{end}"
            if progress is not None:
                progress.set_step(f"{progress_label} {block_index}/{total_blocks} 块 · {first}:{last} 列")
            _pace_value_request()
            if progress is not None:
                progress.check_deadline()
            response = feishu._http_json(
                "%s/sheets/v2/spreadsheets/%s/values/%s?valueRenderOption=ToString"
                "&dateTimeRenderOption=FormattedString" %
                (feishu._OPEN, spreadsheet_token, quote(range_name, safe="")),
                headers={"Authorization": "Bearer " + token})
            if stats is not None:
                stats["requests"] += 1
            data = response.get("data") or {}
            value_range = data.get("valueRange")
            values = value_range.get("values", []) if isinstance(value_range, dict) else None
            width = len(group)
            if not isinstance(values, list) or len(values) > expected:
                raise feishu.FeishuError(f"出货表分块读取范围不匹配：{range_name}")
            current_revision = data.get("revision", value_range.get("revision"))
            if current_revision is None:
                raise feishu.FeishuError(f"出货表读取缺少版本号：{range_name}")
            if revision is not None and current_revision != revision:
                raise feishu.FeishuError("读取过程中出货表发生变化，请重试。")
            revision = current_revision
            normalized = []
            for row in values:
                if not isinstance(row, list) or len(row) > width:
                    raise feishu.FeishuError(f"出货表分块列格式不匹配：{range_name}")
                normalized.append(list(row) + [""] * (width - len(row)))
            normalized.extend([[""] * width for _ in range(expected - len(normalized))])
            columns.append(normalized)
        chunk = [[columns[0][i][0], columns[0][i][1], columns[1][i][0], columns[2][i][0]]
                 for i in range(expected)]
        has_data = any(any(_text(cell) for cell in row) for row in chunk)
        if seen_data and not has_data:
            break
        if stats is not None:
            stats["grid_rows_scanned"] += expected
        seen_data = seen_data or has_data
        yield start, end, chunk


def _iter_projected_rows(token: str, spreadsheet_token: str, sheet: dict,
                         columns: tuple[str, ...], date_keys: tuple[str, ...],
                         stats: dict, progress: _RefreshProgress | None = None,
                         progress_label: str = "读取表",
                         required_columns: tuple[str, ...] = ()):
    header = None
    indexes = None
    stats.update({"grid_rows": (sheet.get("grid_properties") or {}).get("row_count", 0),
                  "grid_columns": (sheet.get("grid_properties") or {}).get("column_count", 0),
                  "rows_read": 0, "parseable_date_rows": 0, "requests": 0,
                  "grid_rows_scanned": 0})
    for _start, _end, chunk in _iter_sheet_value_chunks(
            token, spreadsheet_token, sheet, stats=stats, progress=progress,
            progress_label=progress_label):
        first_chunk = indexes is None
        if first_chunk:
            header_index = adapters.find_header_row(chunk[:15])
            header = adapters.make_cols(chunk[header_index])
            indexes = {name: i for i, name in enumerate(header) if name in columns}
            missing = [name for name in required_columns if name not in indexes]
            if missing:
                raise feishu.FeishuError(
                    f"{_text(sheet.get('title')) or progress_label}缺少必需列：{', '.join(missing)}。"
                    "已停止读取，避免使用不完整订单映射。")
            row_iter = chunk[header_index + 1:]
        else:
            row_iter = chunk
        for raw in row_iter:
            source = adapters.row_to_dict(raw, header)
            if not source:
                continue
            row = {name: source.get(name, "") for name in columns if name in indexes}
            if not row:
                continue
            stats["rows_read"] += 1
            if _row_date(row, *date_keys):
                stats["parseable_date_rows"] += 1
            yield row
    if indexes is None:
        raise feishu.FeishuError("批次售后工作表没有可读取的表头。")


def _rows_for_sheet(token: str, spreadsheet_token: str, sheet: dict) -> list[dict]:
    values = _sheet_values_chunked(token, spreadsheet_token, sheet)
    _headers, rows = feishu._rows_from_values(values)
    return rows


def _shipment_data(app_id: str, app_secret: str, diagnostics: dict | None = None,
                   progress: _RefreshProgress | None = None):
    """Read PO+receipt+SKU quantities from shipment detail columns B/C/E/AK."""
    token = feishu.get_tenant_token(app_id, app_secret)
    receipt_to_po: dict[str, str] = {}
    po_receipt_sku_qty = defaultdict(float)
    po_sku_qty = defaultdict(float)
    po_inbound_qty = defaultdict(float)
    receipt_to_pos = defaultdict(set)
    shipment_pos, po_sku_keys = set(), set()
    quantity_anomaly_rows = ak_with_po_empty_row_count = rows_read = requests = 0
    started_all = time.perf_counter()
    for sheet_index, url in enumerate(SHIPMENT_SHEETS, 1):
        if progress is not None:
            progress.set_step(f"出货表 {sheet_index}/{len(SHIPMENT_SHEETS)} · 读取表清单")
        info = feishu.parse_feishu_url(url)
        spreadsheet = info["token"]
        sheet_id = info.get("sheet_id") or ""
        sheet = _find_sheet(feishu._sheets_of(token, spreadsheet), sheet_id)
        stats = {}
        current_po = ""
        header_checked = False
        sheet_rows = 0
        sheet_anomalies = 0
        for _start, _end, chunk in _iter_shipment_detail_chunks(
                token, spreadsheet, sheet, stats=stats, progress=progress,
                progress_label=f"出货表 {sheet_index}/{len(SHIPMENT_SHEETS)}"):
            header_index = None
            if not header_checked:
                for i, row in enumerate(chunk[:30]):
                    sku_header, po_header = adapters.cell_text(row[0]), adapters.cell_text(row[1])
                    if "SKU" in sku_header.upper() and ("PO#" in po_header.upper() or po_header.upper() == "PO"):
                        header_index = i
                        break
                header_checked = True
            rows = chunk[(header_index + 1 if header_index is not None else 0):]
            for sku_raw, po_raw, qty_raw, receipt_raw in rows:
                sku, explicit_po = adapters.cell_text(sku_raw), adapters.cell_text(po_raw)
                qty_text, receipt = adapters.cell_text(qty_raw), adapters.cell_text(receipt_raw)
                if explicit_po:
                    current_po = explicit_po
                po = explicit_po or current_po
                if not any((sku, explicit_po, qty_text, receipt)):
                    continue
                sheet_rows += 1
                if po:
                    shipment_pos.add(po)
                receipt_match = re.search(r"R\d{8,}", receipt)
                if receipt and not po:
                    ak_with_po_empty_row_count += 1
                if receipt and po:
                    receipt_to_pos[receipt].add(po)
                if po and receipt_match:
                    receipt_code = receipt_match.group(0)
                    receipt_to_po[receipt_code] = po
                parsed_qty = None
                if po and qty_text:
                    try:
                        candidate_qty = float(qty_text.replace(",", ""))
                        if math.isfinite(candidate_qty) and candidate_qty >= 0:
                            parsed_qty = candidate_qty
                            po_inbound_qty[po] += candidate_qty
                    except (ValueError, AttributeError):
                        pass
                if not sku:
                    if qty_text:
                        sheet_anomalies += 1
                    continue
                if not po:
                    # SKU rows before a PO heading cannot be assigned safely.
                    sheet_anomalies += 1
                    continue
                po_sku_keys.add((po, sku.casefold()))
                if parsed_qty is None:
                    sheet_anomalies += 1
                    continue
                po_sku_qty[(po, sku.casefold())] += parsed_qty
                if receipt_match:
                    po_receipt_sku_qty[(po, receipt_match.group(0), sku.casefold())] += parsed_qty
        rows_read += sheet_rows
        requests += stats.get("requests", 0)
        quantity_anomaly_rows += sheet_anomalies
    ak_multiple_po_count = sum(len(pos) > 1 for pos in receipt_to_pos.values())
    result = {"receipt_to_po": receipt_to_po, "po_receipt_sku_qty": dict(po_receipt_sku_qty),
              "po_sku_qty": dict(po_sku_qty), "po_inbound_qty": dict(po_inbound_qty),
              "shipment_pos": shipment_pos, "po_sku_keys": po_sku_keys,
              "ak_with_po_empty_row_count": ak_with_po_empty_row_count,
              "ak_multiple_po_count": ak_multiple_po_count}
    if diagnostics is not None:
        diagnostics.update({"sheet_count": len(SHIPMENT_SHEETS), "rows_read": rows_read,
                            "columns_read": 4, "requests": requests,
                            "elapsed_seconds": round(time.perf_counter() - started_all, 3),
                            "po_mapping_count": len(receipt_to_po),
                            "shipment_po_count": len(shipment_pos),
                            "po_sku_count": len(po_sku_keys),
                            "quantity_anomaly_rows": quantity_anomaly_rows,
                            "ak_with_po_empty_row_count": ak_with_po_empty_row_count,
                            "ak_multiple_po_count": ak_multiple_po_count})
    return result


def _clean_row(row: dict, date_keys: tuple[str, ...]) -> dict:
    # Projected rows already contain only approved columns. Normalize in place
    # to avoid holding a second full copy of the three source tables on a 1 GiB
    # server while building the dashboard.
    for key in tuple(row):
        normalized_key = str(key).strip()
        value = _text(row.pop(key))
        row[normalized_key] = value
    row["__date"] = _row_date(row, *date_keys)
    return row


def build_dashboard(orders: list[dict], logs: list[dict], aftersales: list[dict],
                    po_by_receipt: dict[str, str], *, estimate: bool = False) -> dict:
    """从同步表快照构建安全、脱敏的批次售后看板响应。"""
    orders = [_clean_row(r, ("数据日期", "系统创建时间")) for r in orders]
    logs = [_clean_row(r, ("数据日期", "ibl_add_time")) for r in logs]
    aftersales = [_clean_row(r, ("售后日期",)) for r in aftersales]
    orders = [r for r in orders if r["__date"] >= "2026-08-01"]
    logs = [r for r in logs if r["__date"] >= "2026-08-01"]
    aftersales = [r for r in aftersales if r["__date"] >= "2026-08-01"]

    order_to_woc: dict[str, set[str]] = defaultdict(set)
    for row in orders:
        order_no, woc = _text(row.get("订单号")), _text(row.get("warehouse_order_code"))
        if order_no and woc:
            order_to_woc[order_no].add(woc)

    batches: dict[str, dict] = {}
    woc_to_receipts: dict[str, set[str]] = defaultdict(set)
    woc_sku_to_receipts: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in logs:
        receipt = _text(row.get("receiving_code"))
        if not receipt:
            continue
        batch = batches.setdefault(receipt, {"receiving_code": receipt, "po": "", "po_status": "",
                                             "shipped_qty": 0.0, "attributed": 0.0,
                                             "estimate_count": 0.0, "months": defaultdict(float),
                                             "pending_count": 0, "pending_months": defaultdict(int),
                                             "warehouses": set(), "events": []})
        batch["warehouses"].add(_text(row.get("warehouse_desc")) or _text(row.get("warehouse_id")))
        if _text(row.get("application_code")) == "订单签出":
            try:
                batch["shipped_qty"] += abs(float(_text(row.get("ibl_quantity_change")) or 0))
            except ValueError:
                pass
            woc = _text(row.get("ref_no"))
            if woc:
                woc_to_receipts[woc].add(receipt)
                sku = _text(row.get("product_barcode")).casefold()
                if sku:
                    woc_sku_to_receipts[(woc, sku)].add(receipt)
    # Keep only actual outbound batches (all source inventory receipts are not denominator rows).
    batches = {code: b for code, b in batches.items() if b["shipped_qty"] > 0}

    event_records = []
    pending = 0
    unassigned = 0
    uniquely_attributed = 0
    for row in aftersales:
        order_no = _text(row.get("订单号"))
        sku = _text(row.get("SKU"))
        wocs = order_to_woc.get(order_no, set())
        candidates = set().union(*(woc_to_receipts.get(w, set()) for w in wocs)) if wocs else set()
        # When the aftersale SKU exactly matches shipment product_barcode, use it
        # to disambiguate an order shipped across several receipts. If there is
        # no exact match, retain the full candidate set and do not guess.
        sku_candidates = set().union(*(woc_sku_to_receipts.get((w, sku.casefold()), set())
                                       for w in wocs)) if sku and wocs else set()
        if sku_candidates:
            candidates = sku_candidates
        candidates.intersection_update(batches)
        event = {"date": row["__date"], "month": row["__date"][:7],
                 "sku": sku, "candidate_count": len(candidates)}
        if len(candidates) == 1:
            code = next(iter(candidates))
            batches[code]["attributed"] += 1
            batches[code]["months"][event["month"]] += 1
            batches[code]["events"].append(event)
            uniquely_attributed += 1
            event["status"] = "已归属"
            event["receiving_codes"] = [code]
        elif candidates:
            pending += 1
            event["status"] = "待分摊"
            event["receiving_codes"] = sorted(candidates)
            for code in candidates:
                batches[code]["pending_count"] += 1
                batches[code]["pending_months"][event["month"]] += 1
                if estimate:
                    share = 1 / len(candidates)
                    batches[code]["estimate_count"] += share
                    batches[code]["months"][event["month"]] += share
                    batches[code]["events"].append(event)
        else:
            unassigned += 1
            event["status"] = "无法归属"
            event["receiving_codes"] = []
        event_records.append(event)

    result_batches = []
    for code, batch in batches.items():
        po = _text(po_by_receipt.get(code))
        po_status = "待确认" if po in SPECIAL_POS else ("已对应" if po else "未对应")
        numerator = batch["attributed"] + (batch["estimate_count"] if estimate else 0)
        denominator = batch["shipped_qty"]
        result_batches.append({
            "receiving_code": code, "po": po or "未对应", "po_status": po_status,
            "shipped_qty": denominator, "attributed": batch["attributed"],
            "pending_count": batch["pending_count"],
            "pending_estimate": batch["estimate_count"] if estimate else 0,
            "rate": numerator / denominator if denominator else None,
            "warehouse": next((x for x in batch["warehouses"] if x), "未注明"),
            "monthly": [{"month": m, "count": n} for m, n in sorted(batch["months"].items())],
            "pending_monthly": [{"month": m, "count": n} for m, n in sorted(batch["pending_months"].items())],
        })
    result_batches.sort(key=lambda b: (b["receiving_code"]))
    months = sorted({e["month"] for e in event_records})
    summary = {"batches": len(result_batches), "events": len(event_records),
               "uniquely_attributed": uniquely_attributed, "pending_allocation": pending,
               "unassignable": unassigned, "estimate": bool(estimate),
               "estimated_fraction_total": round(sum(b["pending_estimate"] for b in result_batches), 6)}
    return {"ok": True, "summary": summary, "months": months,
            "batches": result_batches, "events": event_records}


def build_sku_dashboard(orders: list[dict], logs: list[dict], aftersales: list[dict],
                        po_by_receipt: dict[str, str], *, estimate: bool = False,
                        po_receipt_sku_inbound_qty: dict[tuple[str, str, str], float] | None = None,
                        po_sku_inbound_qty: dict[tuple[str, str], float] | None = None,
                        po_inbound_qty: dict[str, float] | None = None,
                        shipment_pos: set[str] | None = None,
                        wayfair_sales_order_numbers: set[str] | None = None) -> dict:
    """Aggregate at PO + receiving code + SKU using the Eccang -> ref_no chain."""
    order_to_woc = defaultdict(set)
    order_to_sales_skus = defaultdict(set)
    for row in orders:
        if _row_date(row, "数据日期", "系统创建时间") < "2026-08-01":
            continue
        order_no, woc = _text(row.get("订单号")), _text(row.get("warehouse_order_code"))
        if order_no and woc:
            platform = _text(row.get("平台")).casefold() or "amazon"
            order_key = (platform, order_no)
            order_to_woc[order_key].add(woc)
            sku = _text(row.get("销售SKU"))
            if sku:
                order_to_sales_skus[order_key].add(sku.casefold())

    rows = {}
    woc_to_keys = defaultdict(set)
    woc_sku_aliases = defaultdict(set)
    for row in logs:
        if _row_date(row, "数据日期", "ibl_add_time") < "2026-08-01":
            continue
        code = _text(row.get("receiving_code"))
        sku = _text(row.get("product_barcode"))
        if not code or not sku:
            continue
        key = (code, sku)
        agg = rows.setdefault(key, {"receiving_code": code, "product_sku": sku,
                                    "shipped_qty": 0.0,
                                    "attributed": 0.0, "estimate_count": 0.0,
                                    "pending_count": 0, "pending_estimate": 0.0,
                                    "months": defaultdict(float), "pending_monthly": defaultdict(int),
                                    "warehouses": set()})
        agg["warehouses"].add(_text(row.get("warehouse_desc")) or _text(row.get("warehouse_id")))
        app_code = _text(row.get("application_code"))
        try:
            delta = float(_text(row.get("ibl_quantity_change")) or 0)
        except ValueError:
            delta = 0.0
        if app_code == "订单签出":
            agg["shipped_qty"] += abs(min(0.0, delta))
            woc = _text(row.get("ref_no"))
            if woc:
                woc_to_keys[woc].add(key)
                woc_sku_aliases[(woc, sku.casefold())].add(key)

    # Restrict numerator candidates to SKU rows with actual outbound quantity.
    rows = {key: agg for key, agg in rows.items() if agg["shipped_qty"] > 0}
    # Count distinct platform/order pairs per PO, rather than shipment units.
    # A shipment may point to multiple receiving codes; each PO still gets the
    # order once, as specified for orders shipped from multiple POs.
    po_sales_orders = defaultdict(lambda: defaultdict(set))
    po_sku_sales_orders = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    woc_to_order_keys = defaultdict(set)
    for order_key, wocs in order_to_woc.items():
        for woc in wocs:
            woc_to_order_keys[woc].add(order_key)
            for receipt, _sku in woc_to_keys.get(woc, set()):
                po = _text(po_by_receipt.get(receipt))
                if po:
                    po_sales_orders[po][order_key[0]].add(order_key)
                    po_sku_sales_orders[po][_sku][order_key[0]].add(order_key)
    known_warehouse_orders = set(woc_to_order_keys)
    unmatched_outbound_refs = set()
    unmatched_outbound_rows = 0
    for log in logs:
        if _row_date(log, "数据日期", "ibl_add_time") < "2026-08-01":
            continue
        if _text(log.get("application_code")) != "订单签出":
            continue
        ref_no = _text(log.get("ref_no"))
        if ref_no and ref_no not in known_warehouse_orders:
            unmatched_outbound_rows += 1
            unmatched_outbound_refs.add(ref_no)
    events, event_candidates, pending, unassigned, assigned = [], [], 0, 0, 0
    wayfair_sales_order_numbers = {_text(value) for value in (wayfair_sales_order_numbers or set())
                                   if _text(value)}
    for row in aftersales:
        order_no = _text(row.get("订单号"))
        event_date = _text(row.get("售后日期"))
        if not event_date or event_date < "2026-08-01":
            continue
        is_wayfair = _text(row.get("来源表")) == "wayfair"
        source_platform = WAYFAIR_PLATFORM if is_wayfair else "amazon"
        # Wayfair's aftersale number must occur in its sales table before it
        # can be joined to a Wayfair Eccang reference number. No cross-platform
        # fallback is allowed for either source.
        if is_wayfair and order_no not in wayfair_sales_order_numbers:
            wocs = set()
        else:
            wocs = order_to_woc.get((source_platform, order_no), set())
        candidates = set().union(*(woc_to_keys.get(woc, set()) for woc in wocs)) if wocs else set()
        source_skus = {_text(row.get(name)).casefold()
                       for name in ("易仓sku", "SKU") if _text(row.get(name))}
        if source_skus:
            sku_wocs = {woc for woc in wocs
                        if order_to_sales_skus.get((source_platform, order_no), set()) & source_skus}
            if sku_wocs:
                candidates = set().union(*(woc_to_keys.get(woc, set()) for woc in sku_wocs))
        exact = set().union(*(woc_sku_aliases.get((woc, sku), set())
                              for woc in wocs for sku in source_skus)) if source_skus else set()
        if exact:
            candidates = exact
        event = {"date": event_date, "month": event_date[:7],
                 "sku": _text(row.get("易仓sku")) or _text(row.get("SKU")),
                 "candidate_count": len(candidates)}
        # Carry the source identity only while aggregating; it is never returned.
        event["_order_key"] = (source_platform, order_no)
        if len(candidates) == 1:
            key = next(iter(candidates))
            rows[key]["attributed"] += 1
            rows[key]["months"][event["month"]] += 1
            assigned += 1
            event["status"] = "已归属"
            event["receiving_codes"] = [key[0]]
            event["product_sku"] = key[1]
        elif candidates:
            pending += 1
            event["status"] = "待分摊"
            event["receiving_codes"] = sorted({key[0] for key in candidates})
            for key in candidates:
                rows[key]["pending_count"] += 1
                rows[key]["pending_monthly"][event["month"]] += 1
                if estimate:
                    share = 1 / len(candidates)
                    rows[key]["estimate_count"] += share
                    rows[key]["months"][event["month"]] += share
        else:
            unassigned += 1
            event["status"] = "无法归属"
            event["receiving_codes"] = []
            event["product_sku"] = ""
        events.append(event)
        event_candidates.append(candidates)

    result_rows = []
    po_aftersale_orders = defaultdict(lambda: defaultdict(set))
    po_sku_aftersale_orders = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    for event, candidates in zip(events, event_candidates):
        order_key = event.get("_order_key")
        if order_key:
            for receipt, _sku in candidates:
                po = _text(po_by_receipt.get(receipt))
                if po:
                    po_aftersale_orders[po][order_key[0]].add(order_key)
                    po_sku_aftersale_orders[po][_sku][order_key[0]].add(order_key)
        event.pop("_order_key", None)
    for (code, sku), agg in rows.items():
        po = _text(po_by_receipt.get(code))
        po_receipt_sku_key = (po, code, sku.casefold())
        inbound_match = (po_receipt_sku_inbound_qty is not None
                         and po_receipt_sku_key in po_receipt_sku_inbound_qty)
        numerator = agg["attributed"] + (agg["estimate_count"] if estimate else 0)
        inbound_qty = (po_receipt_sku_inbound_qty[po_receipt_sku_key]
                       if inbound_match else None)
        po_platforms = set(po_sales_orders.get(po, {}))
        platform_metrics = {}
        for platform in po_platforms:
            sold = len(po_sales_orders[po][platform])
            after = len(po_aftersale_orders.get(po, {}).get(platform, set()))
            platform_metrics[platform] = {"sold_orders": sold, "aftersale_orders": after,
                                          "rate": after / sold if sold else None}
        rate_platforms = po_platforms & {"amazon", WAYFAIR_PLATFORM}
        sold_total = len(set().union(*(po_sales_orders[po][p] for p in rate_platforms))) if rate_platforms else 0
        after_total = len(set().union(*(po_aftersale_orders.get(po, {}).get(p, set())
                                        for p in rate_platforms))) if rate_platforms else 0
        other_platform_sold = len(set().union(*(po_sales_orders[po][p]
                                                  for p in po_platforms - rate_platforms))) if po_platforms - rate_platforms else 0
        canonical_sku = _canonical_component_sku(sku)
        component_skus = [candidate for candidate in po_sku_sales_orders.get(po, {})
                          if _canonical_component_sku(candidate) == canonical_sku]
        sku_sold_by_platform = defaultdict(set)
        sku_after_by_platform = defaultdict(set)
        for component_sku in component_skus:
            for platform, order_keys in po_sku_sales_orders[po][component_sku].items():
                sku_sold_by_platform[platform].update(order_keys)
            for platform, order_keys in po_sku_aftersale_orders.get(po, {}).get(component_sku, {}).items():
                sku_after_by_platform[platform].update(order_keys)
        sku_sold_platforms = set(sku_sold_by_platform)
        sku_rate_platforms = sku_sold_platforms & {"amazon", WAYFAIR_PLATFORM}
        sku_platform_metrics = {}
        for platform in sku_sold_platforms:
            platform_sold = len(sku_sold_by_platform[platform])
            platform_after = len(sku_after_by_platform.get(platform, set()))
            sku_platform_metrics[platform] = {"sold_orders": platform_sold,
                                               "aftersale_orders": platform_after,
                                               "rate": platform_after / platform_sold if platform in sku_rate_platforms and platform_sold else None}
        sku_sold = len(set().union(*(sku_sold_by_platform[p]
                                      for p in sku_rate_platforms))) if sku_rate_platforms else 0
        sku_after = len(set().union(*(sku_after_by_platform.get(p, set())
                                       for p in sku_rate_platforms))) if sku_rate_platforms else 0
        sku_other_sold = len(set().union(*(sku_sold_by_platform[p]
                                            for p in sku_sold_platforms - sku_rate_platforms))) if sku_sold_platforms - sku_rate_platforms else 0
        result_rows.append({"receiving_code": code, "po": po or "未对应",
            "po_status": "待确认" if po in SPECIAL_POS else ("已对应" if po else "未对应"),
            "product_sku": canonical_sku,
            "inbound_qty": inbound_qty,
            "po_sku_inbound_qty": (po_sku_inbound_qty.get((po, sku.casefold()))
                                   if po_sku_inbound_qty is not None else None),
            "po_inbound_total_qty": (po_inbound_qty.get(po)
                                     if po_inbound_qty is not None else None),
            "shipped_qty": agg["shipped_qty"], "attributed": agg["attributed"],
            "sold_orders": sold_total, "aftersale_orders": after_total,
            "rate": after_total / sold_total if sold_total else None,
            "other_platform_sold_orders": other_platform_sold,
            "sku_sold_orders": sku_sold, "sku_aftersale_orders": sku_after,
            "sku_rate": sku_after / sku_sold if sku_sold else None,
            "sku_other_platform_sold_orders": sku_other_sold,
            "sku_platform_metrics": sku_platform_metrics,
            "platform_metrics": platform_metrics,
            "pending_count": agg["pending_count"],
            "pending_estimate": agg["estimate_count"] if estimate else 0,
            "warehouse": next((x for x in agg["warehouses"] if x), "未注明"),
            "monthly": [{"month": m, "count": n} for m, n in sorted(agg["months"].items())],
            "pending_monthly": [{"month": m, "count": n} for m, n in sorted(agg["pending_monthly"].items())]})
    summary_before = {"batches": len({r["receiving_code"] for r in result_rows}),
        "uniquely_attributed": assigned, "pending_allocation": pending, "unassignable": unassigned}
    if shipment_pos is not None:
        rows_before_filter = result_rows
        result_rows = [row for row in rows_before_filter if row["po"] in shipment_pos]
        visible_keys = {(row["receiving_code"], row["product_sku"]) for row in result_rows}
        assigned_after = pending_after = filtered_out_aftersales = 0
        for event, candidates in zip(events, event_candidates):
            if event["status"] == "已归属":
                if candidates & visible_keys:
                    assigned_after += 1
                else:
                    filtered_out_aftersales += 1
            elif event["status"] == "待分摊":
                if candidates & visible_keys:
                    pending_after += 1
                else:
                    filtered_out_aftersales += 1
        summary_after = {"batches": len({r["receiving_code"] for r in result_rows}),
            "uniquely_attributed": assigned_after, "pending_allocation": pending_after,
            "unassignable": unassigned}
    else:
        summary_after = dict(summary_before)
        filtered_out_aftersales = 0
    result_rows.sort(key=lambda row: (row["po"], row["receiving_code"], row["product_sku"]))
    po_skus = defaultdict(set)
    for row in result_rows:
        if row["po"] != "未对应":
            po_skus[row["po"]].add(row["product_sku"])
    for row in result_rows:
        row["po_sku_count"] = len(po_skus.get(row["po"], set()))
    months = sorted({event["month"] for event in events})
    return {"ok": True, "summary": {**summary_after,
        "sku_rows": len(result_rows), "events": len(events), "estimate": bool(estimate),
        "estimated_fraction_total": round(sum(r["pending_estimate"] for r in result_rows), 6)},
        "summary_before_po_filter": summary_before,
        "summary_after_po_filter": summary_after,
        "filtered_out_aftersales": filtered_out_aftersales,
        "months": months, "batches": result_rows, "events": events,
        "diagnostics": {"outbound_order_unmatched_rows": unmatched_outbound_rows,
                        "outbound_order_unmatched_distinct_ref_no": len(unmatched_outbound_refs)}}


def _live_result_file(data_dir: Path | str) -> Path:
    return Path(data_dir) / RESULT_FILENAME


def _status_file(data_dir: Path | str) -> Path:
    return Path(data_dir) / STATUS_FILENAME


def _atomic_json_write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp",
                                         delete=False) as handle:
            temp_path = Path(handle.name)
            json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink(missing_ok=True)


def read_saved_result(data_dir: Path | str, *, estimate: bool = False) -> dict:
    path = _live_result_file(data_dir)
    if not path.exists():
        return {"ok": False, "error": "还没有生成批次数据，请点击“更新数据”。"}
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        view = (stored.get("views") or {}).get("estimate" if estimate else "default")
        if not isinstance(view, dict) or not view.get("ok"):
            raise ValueError("批次结果文件格式不正确。")
        return {**view, "source": "后台结果文件", "generated_at": stored.get("generated_at"),
                "diagnostics": stored.get("diagnostics") or {}}
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"读取批次结果文件失败：{exc}"}


def read_refresh_status(data_dir: Path | str) -> dict:
    path = _status_file(data_dir)
    try:
        status = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except (OSError, json.JSONDecodeError):
        status = None
    if not isinstance(status, dict):
        return {"ok": True, "state": "idle", "message": "尚未请求更新。"}
    if status.get("state") == "running":
        # A process restart releases the OS lock; mark orphaned work as failed.
        lock_context = try_lock(data_dir, _TASK_LOCK_NAME)
        acquired = lock_context.__enter__()
        if acquired:
            lock_context.__exit__(None, None, None)
            status = {"ok": True, "state": "failed", "message": "后台进程已中断，请重新点击更新。",
                      "error": "服务进程在读取完成前退出。",
                      "started_at": status.get("started_at")}
            _atomic_json_write(path, status)
        else:
            lock_context.__exit__(None, None, None)
        if status.get("state") == "running":
            try:
                started_at = datetime.fromisoformat(status.get("started_at", ""))
                if started_at.tzinfo is None:
                    started_at = started_at.replace(tzinfo=TAIPEI)
                status["elapsed_seconds"] = round(
                    (datetime.now(TAIPEI) - started_at.astimezone(TAIPEI)).total_seconds(), 1)
            except (TypeError, ValueError):
                pass
    status.setdefault("ok", True)
    return status


def _build_live_snapshot(app_id: str, app_secret: str,
                         progress: _RefreshProgress | None = None) -> dict:
    if progress is not None:
        progress.set_step("获取飞书表格清单")
    token = feishu.get_tenant_token(app_id, app_secret)
    order_token = _spreadsheet_from_wiki("EGDFwkW3nimA1KkT5xxcS3d1n9c", app_id, app_secret)
    log_token = _spreadsheet_from_wiki("SDh4wQwN6i1VVkkB5jZczpTZnQd", app_id, app_secret)
    order_sheets = feishu._sheets_of(token, order_token)
    log_sheets = feishu._sheets_of(token, log_token)
    order_sheet = _find_orders_sheet(token, order_token, order_sheets, progress=progress)
    log_sheet = _find_sheet(log_sheets, LOG_SHEET_ID)

    diagnostics = {"tables": {}}
    read_sets = (
        ("orders", "订单", order_token, order_sheet, ORDER_COLUMNS, ("数据日期", "系统创建时间")),
        ("logs", "日志", log_token, log_sheet, LOG_COLUMNS, ("数据日期", "ibl_add_time")),
    )
    source_rows = {}
    for name, label, spreadsheet, sheet, columns, date_keys in read_sets:
        if progress is not None:
            row_count = (sheet.get("grid_properties") or {}).get("row_count", 0)
            total_blocks = (row_count + READ_CHUNK_ROWS - 1) // READ_CHUNK_ROWS
            progress.set_step(f"{label} 0/{total_blocks} 块")
        started = time.perf_counter()
        stats = {}
        source_rows[name] = list(_iter_projected_rows(
            token, spreadsheet, sheet, columns, date_keys, stats,
            progress=progress, progress_label=label,
            required_columns=("订单号", "warehouse_order_code") if name == "orders" else ()))
        stats["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        diagnostics["tables"][name] = stats

    aftersale_rows = []
    aftersale_source_diagnostics = {}
    for name, table_id, date_field, sku_fields in AFTERSALE_TABLES:
        if progress is not None:
            progress.set_step(f"售后表 {name}")
        rows, table_diag = _fetch_aftersale_bitable_table(
            token, table_id, name, date_field, sku_fields, progress=progress)
        aftersale_rows.extend(rows)
        aftersale_source_diagnostics[name] = table_diag
    diagnostics["aftersale_tables"] = aftersale_source_diagnostics
    wayfair_sales_order_numbers, wayfair_sales_diagnostics = _fetch_wayfair_sales_order_numbers(
        token, progress=progress)

    order_numbers = {_text(row.get("订单号")) for row in source_rows["orders"] if _text(row.get("订单号"))}
    ref_numbers = {_text(row.get("ref_no")) for row in source_rows["logs"] if _text(row.get("ref_no"))}
    warehouse_order_codes = {_text(row.get("warehouse_order_code"))
                             for row in source_rows["orders"] if _text(row.get("warehouse_order_code"))}
    if not warehouse_order_codes:
        raise feishu.FeishuError(
            "订单工作表已读取，但 warehouse_order_code 全为空；订单到日志 ref_no 的匹配已停止。")
    diagnostics["order_log_ref_intersection_count"] = len(order_numbers & ref_numbers)
    diagnostics["warehouse_order_code_log_ref_intersection_count"] = len(warehouse_order_codes & ref_numbers)
    order_to_woc = defaultdict(set)
    platform_order_numbers = defaultdict(set)
    for row in source_rows["orders"]:
        order_no, woc = _text(row.get("订单号")), _text(row.get("warehouse_order_code"))
        if order_no:
            platform = _text(row.get("平台")).casefold() or "amazon"
            platform_order_numbers[platform].add(order_no)
            if woc:
                order_to_woc[(platform, order_no)].add(woc)
    ref_numbers_by_platform = platform_order_numbers
    wayfair_ref_numbers = ref_numbers_by_platform.get(WAYFAIR_PLATFORM, set())
    wayfair_sales_to_ref_numbers = wayfair_sales_order_numbers & wayfair_ref_numbers
    wayfair_after_diag = aftersale_source_diagnostics.get("wayfair", {})
    wayfair_aftersale_numbers = wayfair_after_diag.get("order_numbers", set())
    wayfair_aftersale_to_sales = wayfair_aftersale_numbers & wayfair_sales_order_numbers
    wayfair_aftersale_to_ref = wayfair_aftersale_to_sales & wayfair_sales_to_ref_numbers
    wayfair_log_ref_numbers = {woc for ref in wayfair_aftersale_to_ref
                               for woc in order_to_woc.get((WAYFAIR_PLATFORM, ref), set())}
    wayfair_aftersale_via_log = {ref for ref in wayfair_aftersale_to_ref
                                 if order_to_woc.get((WAYFAIR_PLATFORM, ref), set()) & ref_numbers}
    wayfair_sales_diagnostics.update({
        "intersection_wayfair_aftersale_order_numbers": len(wayfair_aftersale_to_sales),
        "intersection_wayfair_sales_eccang_reference_numbers": len(wayfair_sales_to_ref_numbers),
        "intersection_wayfair_aftersale_to_eccang_references": len(wayfair_aftersale_to_ref),
        "intersection_wayfair_warehouse_codes_log_ref_no": len(wayfair_log_ref_numbers & ref_numbers),
        "intersection_wayfair_aftersale_to_log_ref_no": len(wayfair_aftersale_via_log),
    })
    diagnostics["wayfair_sales"] = wayfair_sales_diagnostics
    for table_name, table_diag in aftersale_source_diagnostics.items():
        # The public diagnostics contain counts and masked shapes only; raw IDs
        # remain in local working sets and are never serialized.
        ids = table_diag.pop("order_numbers", set())
        source_platform = WAYFAIR_PLATFORM if table_name == "wayfair" else "amazon"
        source_order_numbers = platform_order_numbers.get(source_platform, set())
        table_diag["intersection_eccang_order_numbers"] = len(ids & source_order_numbers)
        table_diag["intersection_log_ref_no_direct"] = len(ids & ref_numbers)
        if table_name == "wayfair":
            linked_order_ids = wayfair_aftersale_via_log
            table_diag["intersection_wayfair_sales_order_numbers"] = len(ids & wayfair_sales_order_numbers)
        else:
            linked_order_ids = {order for order in ids & source_order_numbers
                                if order_to_woc.get((source_platform, order), set()) & ref_numbers}
        table_diag["intersection_via_eccang_to_log_ref_no"] = len(linked_order_ids)
    diagnostics["orders"] = {"order_number_rows": sum(bool(_text(r.get("订单号"))) for r in source_rows["orders"]),
                             "rows_read": len(source_rows["orders"]),
                             "warehouse_order_code_rows": sum(bool(_text(r.get("warehouse_order_code")))
                                                               for r in source_rows["orders"]),
                             "distinct_order_numbers": len(order_numbers),
                             "distinct_warehouse_order_codes": len(warehouse_order_codes),
                             "warehouse_order_code_log_ref_intersection_count": len(warehouse_order_codes & ref_numbers),
                             "selected_sheet_id": _text(order_sheet.get("sheet_id")),
                             "selected_sheet_title": _text(order_sheet.get("title")),
                             "grid_rows": (order_sheet.get("grid_properties") or {}).get("row_count", 0)}
    diagnostics["logs"] = {"ref_no_rows": sum(bool(_text(r.get("ref_no"))) for r in source_rows["logs"]),
                           "distinct_ref_no": len(ref_numbers),
                           "ref_no_sample_shapes": _sample_order_shapes(ref_numbers)}
    diagnostics["logs"]["application_code_counts"] = dict(Counter(
        _text(row.get("application_code")) or "(空)" for row in source_rows["logs"]))
    diagnostics["orders"]["order_number_sample_shapes"] = _sample_order_shapes(order_numbers)
    diagnostics["orders"]["warehouse_order_code_count"] = len(warehouse_order_codes)

    shipment_diagnostics = {}
    shipment_data = _shipment_data(app_id, app_secret, shipment_diagnostics,
                                    progress=progress)
    po_by_receipt = shipment_data["receipt_to_po"]
    po_receipt_sku_inbound_qty = shipment_data["po_receipt_sku_qty"]
    po_sku_inbound_qty = shipment_data["po_sku_qty"]
    po_inbound_qty = shipment_data["po_inbound_qty"]
    shipment_pos = shipment_data["shipment_pos"]
    diagnostics["shipment"] = shipment_diagnostics

    outbound_receipts_by_po_sku = defaultdict(set)
    for row in source_rows["logs"]:
        if (_text(row.get("application_code")) != "订单签出"
                or _row_date(row, "数据日期", "ibl_add_time") < "2026-08-01"):
            continue
        receipt = _text(row.get("receiving_code"))
        sku = _text(row.get("product_barcode"))
        po = _text(po_by_receipt.get(receipt))
        try:
            qty = abs(min(0.0, float(_text(row.get("ibl_quantity_change")) or 0)))
        except ValueError:
            qty = 0
        if po and sku and qty > 0:
            outbound_receipts_by_po_sku[(po, sku.casefold())].add(receipt)
    matched_po_sku = shipment_data["po_sku_keys"] & set(outbound_receipts_by_po_sku)
    diagnostics["shipment"].update({
        "sku_match_count": len(matched_po_sku),
        "sku_unmatched_count": len(shipment_data["po_sku_keys"] - matched_po_sku),
    })

    if progress is not None:
        progress.set_step("计算批次归属")
    default_view = build_sku_dashboard(source_rows["orders"], source_rows["logs"],
                                       aftersale_rows, po_by_receipt,
                                       po_receipt_sku_inbound_qty=po_receipt_sku_inbound_qty,
                                       po_sku_inbound_qty=po_sku_inbound_qty,
                                       po_inbound_qty=po_inbound_qty,
                                       shipment_pos=shipment_pos,
                                       wayfair_sales_order_numbers=wayfair_sales_order_numbers)
    if progress is not None:
        progress.check_deadline()
    estimated_view = build_sku_dashboard(source_rows["orders"], source_rows["logs"],
                                         aftersale_rows, po_by_receipt, estimate=True,
                                         po_receipt_sku_inbound_qty=po_receipt_sku_inbound_qty,
                                         po_sku_inbound_qty=po_sku_inbound_qty,
                                         po_inbound_qty=po_inbound_qty,
                                         shipment_pos=shipment_pos,
                                         wayfair_sales_order_numbers=wayfair_sales_order_numbers)
    sku_names, sku_name_warning = _read_sku_display_names(token, app_id, app_secret)
    for dashboard in (default_view, estimated_view):
        _attach_sku_display_names(dashboard, sku_names)
    visible_skus = {_text(row.get("product_sku")) for row in default_view.get("batches", [])}
    diagnostics["sku_pairing"] = {
        "matched_skus": len(visible_skus & sku_names.keys()),
        "unmatched_skus": len(visible_skus - sku_names.keys()),
    }
    if sku_name_warning:
        diagnostics["sku_pairing"]["warning"] = sku_name_warning
    if progress is not None:
        progress.check_deadline()
    generated_at = datetime.now(TAIPEI).isoformat(timespec="seconds")
    return {"generated_at": generated_at, "diagnostics": diagnostics,
            "views": {"default": default_view, "estimate": estimated_view}}


def _refresh_worker(data_dir: Path, app_id: str, app_secret: str,
                    progress: _RefreshProgress, lock_context) -> None:
    try:
        with feishu.track_http_requests(progress.before_http_request):
            result = _build_live_snapshot(app_id, app_secret, progress=progress)
        progress.check_deadline()
        _atomic_json_write(_live_result_file(data_dir), result)
        status = {"ok": True, "state": "succeeded", "message": "更新完成。",
                  **progress.final_fields(), "generated_at": result["generated_at"],
                  "diagnostics": result["diagnostics"]}
        _atomic_json_write(_status_file(data_dir), status)
    except Exception as exc:
        error = str(exc).strip() or type(exc).__name__
        if progress.deadline_reached() and not isinstance(exc, TimeoutError):
            error = f"后台读取超过 {REFRESH_TIMEOUT_SECONDS // 60} 分钟，已中止。原始错误：{error}"
        status = {"ok": True, "state": "failed", "message": "读取失败。",
                  "error": error,
                  **progress.final_fields()}
        _atomic_json_write(_status_file(data_dir), status)
    finally:
        lock_context.__exit__(None, None, None)


def start_refresh(data_dir: Path | str, app_id: str, app_secret: str) -> dict:
    """Start a single on-demand read task; nothing is fetched during app startup."""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    with _TASK_STATE_LOCK:
        lock_context = try_lock(root, _TASK_LOCK_NAME)
        if not lock_context.__enter__():
            lock_context.__exit__(None, None, None)
            status = read_refresh_status(root)
            if status.get("state") != "running":
                status = {"ok": True, "state": "running", "message": "已有后台任务正在读取。"}
            return status
        job_id = uuid.uuid4().hex
        started_at = datetime.now(TAIPEI).isoformat(timespec="seconds")
        progress = _RefreshProgress(root, job_id, started_at)
        status = {"ok": True, "state": "running", "message": "读取中。",
                  **progress.final_fields()}
        _atomic_json_write(_status_file(root), status)
        thread = threading.Thread(target=_refresh_worker,
                                  args=(root, app_id, app_secret, progress, lock_context),
                                  name="batch-aftersale-refresh", daemon=True)
        try:
            thread.start()
        except Exception as exc:
            lock_context.__exit__(None, None, None)
            status = {"ok": True, "state": "failed", "message": "后台任务启动失败。",
                      "error": str(exc).strip() or type(exc).__name__, "job_id": job_id}
            _atomic_json_write(_status_file(root), status)
        return status


def load_snapshot(directory: Path, *, estimate: bool = False) -> dict:
    """仅供离线回放/QA 使用；生产路由不会自动查找本地快照。"""
    def read_csv(name: str) -> list[dict]:
        with (Path(directory) / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    po_path = Path(directory) / "log-receiving-code-to-po.xlsx"
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("需要 openpyxl 读取本地 PO 回放文件") from exc
    book = openpyxl.load_workbook(po_path, data_only=True, read_only=True)
    rows = list(book["日志入库单号→PO"].iter_rows(values_only=True))
    po = {_text(r[0]): _text(r[1]) for r in rows[1:] if r and _text(r[0]) and _text(r[1])}
    return build_dashboard(read_csv("orders.csv"), read_csv("batch-log.csv"),
                           read_csv("aftersale-orders.csv"), po, estimate=estimate)
