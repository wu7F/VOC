# -*- coding: utf-8 -*-
"""只读独立站销量与售后看板。

独立站两张表使用自身 SKU，不经过 Amazon/Wayfair 配对或模糊匹配。
每条有效记录计 1，日期按 Asia/Taipei 归入自然月。源表只读。
"""

from __future__ import annotations

import copy
import re
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import feishu
from .bitable_board import BoardError, fetch_fields, fetch_records

UTC8 = timezone(timedelta(hours=8), "Asia/Taipei")
APP_TOKEN = "EmsLbLeKSasY4ZsXhYocpwaInKj"
SALES_TABLE = "tblU582ZjhDZvzO4"
AFTERSALE_TABLE = "tblST8zuOCkTaSnD"
REASON_FIELD = "内容要点-文本格式"
DETAIL_FIELD = "问题详细描述"

_CACHE = {}
_LOCK = threading.Lock()
_TTL = 30.0
_DATE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_SPLIT_RE = re.compile(r"[,，、;；\n\r|]")
_BRACKETS = {"(": ")", "（": "）", "[": "]", "【": "】"}
_MULTIPLIER_RE = re.compile(r"\*(\d+)$")


def _text(value) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value).strip()
    return ""


def _sales_sku_and_quantity(fields):
    """Read an explicit trailing *N marker from SKU or order amount."""
    raw_sku = _text(fields.get("SKU"))
    raw_amount = fields.get("订单金额")
    markers = []
    for value in (raw_sku, raw_amount if isinstance(raw_amount, str) else ""):
        match = _MULTIPLIER_RE.search(value)
        if match:
            markers.append(int(match.group(1)))
    quantity = markers[0] if markers and markers[0] >= 1 else 1
    if len(set(markers)) > 1:
        return raw_sku, 1, "conflicting_multiplier"
    sku = _MULTIPLIER_RE.sub("", raw_sku).strip()
    return sku, quantity, ("multiplier_%d" % quantity) if markers else None


def _amount_diagnostic(fields):
    value = fields.get("订单金额")
    if value is None or (isinstance(value, str) and not value.strip()):
        return "amount_blank"
    if isinstance(value, bool):
        return "amount_invalid"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "amount_invalid"
    if number == 0:
        return "amount_zero"
    return None


def _month(value):
    try:
        if isinstance(value, bool):
            return None
        dt = datetime.fromtimestamp(float(value) / 1000.0, UTC8)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return "%04d-%02d" % (dt.year, dt.month)


def split_reasons(value):
    """拆分括号外分隔符，空值或空段归入“未注明”。"""
    text = _text(value)
    if not text:
        return ["未注明"]
    parts, buf, stack = [], [], []
    for ch in text:
        if ch in _BRACKETS:
            stack.append(_BRACKETS[ch])
            buf.append(ch)
        elif stack and ch == stack[-1]:
            stack.pop()
            buf.append(ch)
        elif not stack and _SPLIT_RE.match(ch):
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf).strip())
    return [part for part in parts if part] or ["未注明"]


def _rate(numerator, denominator):
    if denominator is None or denominator <= 0:
        return None
    return round(numerator * 100.0 / denominator, 4)


def _entry(numerator, denominator):
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": _rate(numerator, denominator),
    }


def _empty(fetched_at, message, diagnostics=None):
    return {
        "ok": False,
        "platform": "Independent",
        "error": message,
        "fetched_at": fetched_at,
        "last_success_at": None,
        "stale": False,
        "months": [],
        "teams": [],
        "independent": {"total": None, "sku_month": [], "reasons": {"field_items": []}},
        "diagnostics": list(diagnostics or []),
    }


def _validate_fields(token, table_id, required, http):
    return fetch_fields(token, APP_TOKEN, table_id, http=http,
                        required_fields=required)


def _read(token, table_id, required, http):
    _validate_fields(token, table_id, required, http)
    records, page_count = fetch_records(token, APP_TOKEN, table_id, http=http)
    return records, page_count


def _build(token, app_id, app_secret, now, http=None):
    fetched_at = now.isoformat()
    diagnostics = []
    try:
        sales, sales_pages = _read(
            token, SALES_TABLE, {"SKU": 1, "订单号": 1, "订单时间": 5}, http)
        returns, return_pages = _read(
            token, AFTERSALE_TABLE,
            {"SKU": 1, "订单时间": 5, REASON_FIELD: 1}, http)
    except (BoardError, Exception) as exc:
        return _empty(fetched_at, "SHOPIFY 源表读取失败：%s" % str(exc)[:180])

    sales_counts = defaultdict(int)
    return_counts = defaultdict(int)
    reasons = defaultdict(int)
    sales_skus = set()
    invalid_sales = {"missing_sku": 0, "missing_date": 0}
    invalid_returns = {"missing_sku": 0, "missing_date": 0}
    invalid_sales_rows = 0
    invalid_return_rows = 0
    sales_units = 0
    multiplier_counts = defaultdict(int)
    amount_diagnostics = defaultdict(int)
    valid_months = set()

    parsed_sales = []
    for rec in sales:
        fields = rec.get("fields") if isinstance(rec, dict) else {}
        fields = fields if isinstance(fields, dict) else {}
        sku, quantity, marker = _sales_sku_and_quantity(fields)
        month = _month(fields.get("订单时间"))
        order = _text(fields.get("订单号"))
        amount_issue = None if marker else _amount_diagnostic(fields)
        if amount_issue:
            amount_diagnostics[amount_issue] += 1
        if marker:
            multiplier_counts[marker] += 1
        if not sku:
            invalid_sales["missing_sku"] += 1
        if not month:
            invalid_sales["missing_date"] += 1
        if not sku or not month:
            invalid_sales_rows += 1
        key = (month, order, sku) if month and order and sku else None
        parsed_sales.append({"key": key, "sku": sku, "month": month,
                             "quantity": quantity})

    # Adjacent identical order/SKU runs represent duplicate source rows. Keep
    # one unit for a repeated run; leave separated repeats untouched and report them.
    run_counts = defaultdict(int)
    i = 0
    while i < len(parsed_sales):
        row = parsed_sales[i]
        if not row["sku"] or not row["month"]:
            i += 1
            continue
        key = row["key"]
        j = i + 1
        if key is not None:
            while j < len(parsed_sales) and parsed_sales[j]["key"] == key:
                j += 1
        run_length = j - i if key is not None else 1
        quantity = 1 if run_length > 1 else row["quantity"]
        sales_counts[(row["sku"], row["month"])] += quantity
        sales_units += quantity
        sales_skus.add(row["sku"])
        valid_months.add(row["month"])
        if key is not None:
            run_counts[key] += 1
        i = j if key is not None else i + 1

    nonconsecutive = [(key, count) for key, count in run_counts.items() if count > 1]
    if nonconsecutive:
        details = ["订单 %s / SKU %s（分成 %d 段）" % (key[1], key[2], count)
                   for key, count in sorted(nonconsecutive)]
        diagnostics.append({
            "level": "warning", "code": "nonconsecutive_duplicate_orders",
            "count": len(nonconsecutive),
            "message": "同订单号和完整 SKU 的重复记录不连续，未合并：" + "；".join(details),
        })

    for rec in returns:
        fields = rec.get("fields") if isinstance(rec, dict) else {}
        fields = fields if isinstance(fields, dict) else {}
        sku, month = _text(fields.get("SKU")), _month(fields.get("订单时间"))
        if not sku:
            invalid_returns["missing_sku"] += 1
        if not month:
            invalid_returns["missing_date"] += 1
        if not sku or not month:
            invalid_return_rows += 1
            continue
        return_counts[(sku, month)] += 1
        sales_skus.add(sku)
        valid_months.add(month)
        for label in split_reasons(fields.get(REASON_FIELD)):
            reasons[(sku, month, label)] += 1

    if not valid_months:
        diagnostics.append({"level": "warning", "code": "no_valid_rows", "message": "没有可按 SKU 和订单时间统计的 SHOPIFY 记录。"})
        return _empty(fetched_at, "SHOPIFY 没有有效记录。", diagnostics)

    current = "%04d-%02d" % (now.year, now.month)
    start = min(valid_months)
    end = max(max(valid_months), current)
    months = []
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    while (y, m) <= (ey, em):
        months.append("%04d-%02d" % (y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1

    sku_month = []
    for sku in sorted(sales_skus):
        for month in months:
            denominator = sales_counts.get((sku, month), 0)
            numerator = return_counts.get((sku, month), 0)
            # A month with no sales remains unknown in the rate and is rendered blank.
            den_value = denominator if denominator > 0 else None
            num_value = numerator if denominator > 0 else None
            row = _entry(num_value, den_value)
            row.update({"sku": sku, "month": month})
            sku_month.append(row)

    total = {}
    for month in months:
        denominator = sum(sales_counts.get((sku, month), 0) for sku in sales_skus)
        numerator = sum(return_counts.get((sku, month), 0) for sku in sales_skus)
        total[month] = _entry(numerator if denominator else None,
                              denominator if denominator else None)

    reason_items = []
    for sku, month in sorted({(s, m) for s, m, _ in reasons}):
        subtotal = sum(v for (s, mo, _label), v in reasons.items() if s == sku and mo == month)
        for (s, mo, label), count in sorted(reasons.items()):
            if s != sku or mo != month:
                continue
            item = {"sku": sku, "month": month, "category": label,
                    "count": count, "share": round(count * 100.0 / subtotal, 4) if subtotal else None}
            reason_items.append(item)

    total_reason_counts = defaultdict(int)
    for (sku, month, label), count in reasons.items():
        total_reason_counts[(month, label)] += count
    for month in sorted({month for month, _label in total_reason_counts}):
        subtotal = sum(v for (mo, _label), v in total_reason_counts.items() if mo == month)
        for (mo, label), count in sorted(total_reason_counts.items()):
            if mo != month:
                continue
            reason_items.append({"sku": "全部 SKU", "month": month,
                                 "category": label, "count": count,
                                 "share": round(count * 100.0 / subtotal, 4) if subtotal else None})
    all_reason_counts = defaultdict(int)
    for (month_key, label), count in total_reason_counts.items():
        all_reason_counts[label] += count
    all_subtotal = sum(all_reason_counts.values())
    for label, count in sorted(all_reason_counts.items()):
        reason_items.append({"sku": "全部 SKU", "month": "全部月份",
                             "category": label, "count": count,
                             "share": round(count * 100.0 / all_subtotal, 4) if all_subtotal else None})

    invalid_counts = {
        "sales_invalid_rows": invalid_sales_rows,
        "sales_missing_sku": invalid_sales["missing_sku"],
        "sales_missing_date": invalid_sales["missing_date"],
        "aftersale_invalid_rows": invalid_return_rows,
        "aftersale_missing_sku": invalid_returns["missing_sku"],
        "aftersale_missing_date": invalid_returns["missing_date"],
    }
    for code, count in amount_diagnostics.items():
        if count:
            diagnostics.append({"level": "warning", "code": code,
                                "message": "SHOPIFY 订单金额异常 %s=%d，销量按1计。" % (code, count)})
    for marker, count in sorted(multiplier_counts.items()):
        diagnostics.append({"level": "info", "code": "sales_%s" % marker,
                            "message": "SHOPIFY 明确倍数 %s 出现 %d 行，按该倍数计销量。" % (marker, count)})
    for code, count in invalid_counts.items():
        if count:
            diagnostics.append({"level": "warning", "code": code,
                                "message": "SHOPIFY 异常行 %s=%d，未计入统计。" % (code, count)})

    shop = {"account": "SHOPIFY", "display_name": "SHOPIFY", "months": {
        month: total[month]["denominator"] for month in months
        }, "units_known": sales_units, "skus": []}
    for sku in sorted(sales_skus):
        shop["skus"].append({"sku": sku, "display_name": sku,
                              "sold": {month: sales_counts.get((sku, month), None) or None for month in months}})

    return {
        "ok": True, "platform": "Independent", "version": 1,
        "fetched_at": fetched_at, "last_success_at": fetched_at,
        "stale": False, "error": None, "months": months,
        "current_month": current, "current_month_partial": True,
        "source": {"table_name": "SHOPIFY 销量与售后", "sales_table_id": SALES_TABLE,
                    "aftersale_table_id": AFTERSALE_TABLE, "sales_row_count": len(sales),
                    "aftersale_row_count": len(returns), "sales_page_count": sales_pages,
                    "aftersale_page_count": return_pages, "sales_invalid_rows": invalid_sales_rows,
                    "aftersale_invalid_rows": invalid_return_rows},
        "teams": [{"name": "Independent", "shops": [shop], "unpaired_units": 0,
                   "unpaired_skus": [], "unpaired": {"known_qty": 0, "has_unknown": False, "skus": []}}],
        "independent": {"total": total, "sku_month": sku_month,
                        "reasons": {"connected": True, "field_items": reason_items,
                                    "field_name": REASON_FIELD}},
        "diagnostics": diagnostics,
    }


def get_board(app_id, app_secret, *, refresh=False, now_fn=None, http=None, cache=None):
    now = now_fn() if now_fn else datetime.now(UTC8)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC8)
    now = now.astimezone(UTC8)
    cache = cache if cache is not None else _CACHE
    key = (app_id, app_secret, APP_TOKEN)
    entry = cache.get(key)
    if not refresh and entry and time.time() < entry["expires"]:
        return copy.deepcopy(entry["snapshot"])
    with _LOCK:
        entry = cache.get(key)
        if not refresh and entry and time.time() < entry["expires"]:
            return copy.deepcopy(entry["snapshot"])
        previous = copy.deepcopy(entry["snapshot"]) if entry and entry.get("snapshot") else None
        try:
            token = feishu.get_tenant_token(app_id, app_secret)
            snapshot = _build(token, app_id, app_secret, now, http=http)
        except Exception as exc:
            snapshot = _empty(now.isoformat(), "SHOPIFY 数据加载失败：%s" % str(exc)[:180])
        if not snapshot.get("ok") and previous is not None:
            previous["stale"] = True
            previous["error"] = snapshot.get("error") or "SHOPIFY 源表刷新失败，显示上次成功数据。"
            return previous
        if snapshot.get("ok"):
            cache[key] = {"snapshot": copy.deepcopy(snapshot), "expires": time.time() + _TTL}
        return snapshot
