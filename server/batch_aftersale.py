# -*- coding: utf-8 -*-
"""只读批次售后率看板的数据读取和归属计算。"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import adapters, feishu
from .sales_lock import try_lock

TAIPEI = ZoneInfo("Asia/Taipei")
ORDER_WIKI = "https://oms7tcl6bo.feishu.cn/wiki/EGDFwkW3nimA1KkT5xxcS3d1n9c?sheet=SgTdu"
LOG_WIKI = "https://oms7tcl6bo.feishu.cn/wiki/SDh4wQwN6i1VVkkB5jZczpTZnQd"
AFTERSALE_SHEET_TITLE = "售后订单"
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

ORDER_COLUMNS = ("订单号", "warehouse_order_code", "数据日期", "系统创建时间")
LOG_COLUMNS = ("application_code", "ref_no", "receiving_code", "ibl_quantity_change",
               "数据日期", "ibl_add_time", "warehouse_desc", "warehouse_id", "product_barcode")
AFTERSALE_COLUMNS = ("订单号", "售后日期", "SKU", "来源表")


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


def _read_target_sheets(app_id: str, app_secret: str) -> tuple[list[dict], list[dict], list[dict]]:
    """Compatibility helper for offline tests; live refresh uses streaming readers."""
    order_token = _spreadsheet_from_wiki("EGDFwkW3nimA1KkT5xxcS3d1n9c", app_id, app_secret)
    log_token = _spreadsheet_from_wiki("SDh4wQwN6i1VVkkB5jZczpTZnQd", app_id, app_secret)
    token = feishu.get_tenant_token(app_id, app_secret)
    order_sheets = feishu._sheets_of(token, order_token)
    log_sheets = feishu._sheets_of(token, log_token)
    order_sheet = _find_sheet(order_sheets, "SgTdu")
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


def _iter_projected_rows(token: str, spreadsheet_token: str, sheet: dict,
                         columns: tuple[str, ...], date_keys: tuple[str, ...],
                         stats: dict, progress: _RefreshProgress | None = None,
                         progress_label: str = "读取表"):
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


def _shipment_po_map(app_id: str, app_secret: str, diagnostics: dict | None = None,
                     progress: _RefreshProgress | None = None) -> dict[str, str]:
    """分块读取出货表 C、AK 两列，处理后只保留 PO 与入库单号映射。"""
    out: dict[str, str] = {}
    if progress is not None:
        progress.set_step("出货表 · 鉴权")
    token = feishu.get_tenant_token(app_id, app_secret)
    shipment_stats = {"sheets": [], "rows_read": 0, "columns_read": 2, "requests": 0}
    started_all = time.perf_counter()
    for sheet_index, url in enumerate(SHIPMENT_SHEETS, 1):
        sheet_started = time.perf_counter()
        if progress is not None:
            progress.set_step(f"出货表 {sheet_index}/{len(SHIPMENT_SHEETS)} · 读取表清单")
        info = feishu.parse_feishu_url(url)
        spreadsheet = info["token"]
        sheet_id = info.get("sheet_id") or ""
        sheet = _find_sheet(feishu._sheets_of(token, spreadsheet), sheet_id)
        props = sheet.get("grid_properties") or {}
        if type(props.get("column_count")) is not int or props["column_count"] < 37:
            raise feishu.FeishuError("出货表没有包含 C 列和 AK 列。")
        current_po = ""
        header_found = False
        sheet_rows = 0
        sheet_stats = {"requests": 0}
        for _start, _end, chunk in _iter_sheet_column_pair_chunks(
                token, spreadsheet, sheet, stats=sheet_stats, progress=progress,
                progress_label=f"出货表 {sheet_index}/{len(SHIPMENT_SHEETS)}"):
            if not header_found:
                header_index = next((i for i, row in enumerate(chunk[:30])
                                     if ("PO#" in adapters.cell_text(row[0])
                                         or adapters.cell_text(row[0]) == "PO")
                                     and "入库单号" in adapters.cell_text(row[1])), None)
                header_index = 0 if header_index is None else header_index
                rows = chunk[header_index + 1:]
                header_found = True
            else:
                rows = chunk
            for row in rows:
                if not any(_text(cell) for cell in row):
                    continue
                sheet_rows += 1
                po = adapters.cell_text(row[0] if row else "")
                code = adapters.cell_text(row[1] if len(row) > 1 else "")
                if po:
                    current_po = po
                match = re.search(r"R\d{8,}", code)
                if current_po and match:
                    out[match.group(0)] = current_po
        shipment_stats["rows_read"] += sheet_rows
        shipment_stats["requests"] += sheet_stats["requests"]
        shipment_stats["sheets"].append({
            "sheet_id": sheet_id, "rows_read": sheet_rows, "columns_read": 2,
            "grid_columns": props.get("column_count", 0),
            "grid_rows": props.get("row_count", 0),
            "grid_rows_scanned": sheet_stats.get("grid_rows_scanned", 0),
            "requests": sheet_stats["requests"],
            "elapsed_seconds": round(time.perf_counter() - sheet_started, 3),
        })
    shipment_stats["elapsed_seconds"] = round(time.perf_counter() - started_all, 3)
    shipment_stats["po_mapping_count"] = len(out)
    if diagnostics is not None:
        diagnostics.update(shipment_stats)
    return out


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
    order_sheet = _find_sheet(order_sheets, "SgTdu")
    log_sheet = _find_sheet(log_sheets, LOG_SHEET_ID)
    aftersale_sheet = next((s for s in order_sheets if s.get("title") == AFTERSALE_SHEET_TITLE), None)
    if not aftersale_sheet:
        raise feishu.FeishuError("订单电子表格中找不到“售后订单”工作表。")

    diagnostics = {"tables": {}}
    read_sets = (
        ("orders", "订单", order_token, order_sheet, ORDER_COLUMNS, ("数据日期", "系统创建时间")),
        ("logs", "日志", log_token, log_sheet, LOG_COLUMNS, ("数据日期", "ibl_add_time")),
        ("aftersales", "售后订单", order_token, aftersale_sheet, AFTERSALE_COLUMNS, ("售后日期",)),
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
            progress=progress, progress_label=label))
        stats["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        diagnostics["tables"][name] = stats

    order_numbers = {_text(row.get("订单号")) for row in source_rows["orders"] if _text(row.get("订单号"))}
    ref_numbers = {_text(row.get("ref_no")) for row in source_rows["logs"] if _text(row.get("ref_no"))}
    diagnostics["order_log_ref_intersection_count"] = len(order_numbers & ref_numbers)

    shipment_diagnostics = {}
    po_by_receipt = _shipment_po_map(app_id, app_secret, shipment_diagnostics,
                                     progress=progress)
    diagnostics["shipment"] = shipment_diagnostics

    if progress is not None:
        progress.set_step("计算批次归属")
    default_view = build_dashboard(source_rows["orders"], source_rows["logs"],
                                   source_rows["aftersales"], po_by_receipt)
    if progress is not None:
        progress.check_deadline()
    estimated_view = build_dashboard(source_rows["orders"], source_rows["logs"],
                                     source_rows["aftersales"], po_by_receipt, estimate=True)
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
