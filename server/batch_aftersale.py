# -*- coding: utf-8 -*-
"""只读批次售后率看板的数据读取和归属计算。"""
from __future__ import annotations

import csv
import io
import re
import threading
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import feishu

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
_LIVE_CACHE_LOCK = threading.Lock()
_LIVE_CACHE = {"loaded_at": 0.0, "value": None}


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
    """只读三个指定工作表；售后表按订单表电子表格中的工作表名定位。"""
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


def _sheet_values_chunked(token: str, spreadsheet_token: str, sheet: dict) -> list[list]:
    props = sheet.get("grid_properties") or {}
    row_count, column_count = props.get("row_count"), props.get("column_count")
    if type(row_count) is not int or row_count < 1 or type(column_count) is not int or column_count < 1:
        raise feishu.FeishuError("批次售后工作表网格信息不完整。")
    sheet_id = sheet.get("sheet_id") or ""
    end_column = _column_name(column_count)
    result: list[list] = []
    revision = None
    has_seen_data = False
    stopped_on_empty_chunk = False
    rows_read = 0
    for start in range(1, row_count + 1, READ_CHUNK_ROWS):
        end = min(start + READ_CHUNK_ROWS - 1, row_count)
        range_name = f"{sheet_id}!A{start}:{end_column}{end}"
        encoded_range = quote(range_name, safe="")
        response = feishu._http_json(
            "%s/sheets/v2/spreadsheets/%s/values/%s?valueRenderOption=ToString"
            "&dateTimeRenderOption=FormattedString" %
            (feishu._OPEN, spreadsheet_token, encoded_range),
            headers={"Authorization": "Bearer " + token})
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
            if not isinstance(row, list) or len(row) > column_count:
                raise feishu.FeishuError(f"批次售后工作表分块行格式不匹配：{range_name}")
            chunk_rows.append(list(row) + [""] * (column_count - len(row)))
        # Sheets omits trailing empty rows from values; restore their positions
        # so subsequent chunks remain aligned and no row range is skipped.
        chunk_rows.extend([[""] * column_count for _ in range(expected_rows - len(values))])
        if has_seen_data and not any(any(_text(cell) for cell in row) for row in chunk_rows):
            stopped_on_empty_chunk = True
            break
        result.extend(chunk_rows)
        rows_read += expected_rows
        if len(result) != rows_read:
            raise feishu.FeishuError("批次售后工作表分块拼接行数不一致。")
        if any(any(_text(cell) for cell in row) for row in chunk_rows):
            has_seen_data = True
    if len(result) != rows_read or (not stopped_on_empty_chunk and rows_read != row_count):
        raise feishu.FeishuError(
            f"批次售后工作表读取行数不一致：预期 {rows_read}，实际 {len(result)}")
    return result


def _rows_for_sheet(token: str, spreadsheet_token: str, sheet: dict) -> list[dict]:
    values = _sheet_values_chunked(token, spreadsheet_token, sheet)
    _headers, rows = feishu._rows_from_values(values)
    return rows


def _shipment_po_map(app_id: str, app_secret: str) -> dict[str, str]:
    """读取三个出货工作表的 C 列 PO#、AK 列入库单号，向下填充合并单元格。"""
    out: dict[str, str] = {}
    token = feishu.get_tenant_token(app_id, app_secret)
    for url in SHIPMENT_SHEETS:
        info = feishu.parse_feishu_url(url)
        spreadsheet = info["token"]
        sheet_id = info.get("sheet_id") or ""
        values, _name = feishu.fetch_sheets_rows(token, spreadsheet, sheet_id)
        if not values:
            continue
        head = next((i for i, row in enumerate(values[:30])
                     if any("PO#" in _text(x) or _text(x) == "PO" for x in row)
                     and any("入库单号" in _text(x) for x in row)), None)
        if head is None:
            # Known workbook layout is C=PO, AK=receiving code; tolerate title rows.
            head = 0
            po_col, code_col = 2, 36
        else:
            header = values[head]
            po_col = next((i for i, v in enumerate(header) if "PO#" in _text(v) or _text(v) == "PO"), 2)
            code_col = next((i for i, v in enumerate(header) if "入库单号" in _text(v)), 36)
        current_po = ""
        for row in values[head + 1:]:
            po = _text(row[po_col] if len(row) > po_col else "")
            code = _text(row[code_col] if len(row) > code_col else "")
            if po:
                current_po = po
            # Extract only the actual receiving code after the source label.
            match = re.search(r"R\d{8,}", code)
            if current_po and match:
                out[match.group(0)] = current_po
    return out


def _clean_row(row: dict, date_keys: tuple[str, ...]) -> dict:
    cleaned = {str(k).strip(): _text(v) for k, v in row.items()}
    parsed = _row_date(cleaned, *date_keys)
    cleaned["__date"] = parsed
    return cleaned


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
                 "order_no": order_no, "sku": sku,
                 "source": _text(row.get("来源表")), "candidate_count": len(candidates)}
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


def load_live(app_id: str, app_secret: str, *, estimate: bool = False,
              refresh: bool = False) -> dict:
    """最多缓存 5 分钟，避免筛选和归属开关重复拉取 5 万行日志。"""
    with _LIVE_CACHE_LOCK:
        cached = _LIVE_CACHE["value"]
        fresh = time.time() - _LIVE_CACHE["loaded_at"] < 300
    if refresh or not cached or not fresh:
        source_rows = _read_target_sheets(app_id, app_secret)
        po = _shipment_po_map(app_id, app_secret)
        with _LIVE_CACHE_LOCK:
            _LIVE_CACHE["value"] = (source_rows, po)
            _LIVE_CACHE["loaded_at"] = time.time()
    else:
        source_rows, po = cached
    return build_dashboard(*source_rows, po, estimate=estimate)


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
