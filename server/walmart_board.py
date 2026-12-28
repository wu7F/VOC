# -*- coding: utf-8 -*-
"""只读 Walmart 销量与售后看板聚合。"""
from __future__ import annotations

import copy
import math
import re
import threading
import time
import urllib.parse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from . import adapters, feishu
from .aftersale_live import _is_t01
from .bitable_board import BoardError, fetch_fields, fetch_records

APP_TOKEN = "EmsLbLeKSasY4ZsXhYocpwaInKj"
SALES_TABLE_ID = "tblX7gkhRSUOUCsl"
AFTERSALE_SPREADSHEET = "NeGss3bOFhXd9Dt0pK5cKvNun6e"
UTC8 = timezone(timedelta(hours=8), "Asia/Taipei")
STORE_ORDER = ("korner", "xichenus", "XIJIA", "Southwest", "Tianyichen")
STORE_LABELS = {"korner": "Walmart Korner", "xichenus": "Walmart 喜宸", "XIJIA": "Walmart 玺家", "Southwest": "Walmart Southwest", "Tianyichen": "Walmart 天一辰"}
AFTER_STORE_MAP = {v.casefold(): k for k, v in STORE_LABELS.items()}
AFTER_STORE_MAP.update({"walmart xichen": "xichenus", "walmart korner": "korner", "walmart xijia": "XIJIA", "walmart southwest": "Southwest", "walmart tianyichen": "Tianyichen", "walmart 天一辰": "Tianyichen", "walmart 喜宸": "xichenus", "walmart 玺家": "XIJIA"})
SHEET_RE = re.compile(r"^26\.(\d{1,2})$")
CACHE_TTL = 30
_CACHE = {}
_LOCK = threading.Lock()


def _text(v):
    if v is None or isinstance(v, bool): return ""
    return str(v).strip()


def _looks_like_formula(v):
    """Reject formula expressions when the sheet API returns them as cell text."""
    return bool(re.match(r"^\s*=?\s*[A-Za-z_][A-Za-z0-9_.]*\s*\(", _text(v)))


def _month_from_sales(v):
    try:
        if isinstance(v, bool): return None
        dt = datetime.fromtimestamp(float(v) / 1000, timezone.utc).astimezone(UTC8)
        return dt.strftime("%Y-%m")
    except (TypeError, ValueError, OverflowError, OSError): return None


def _month_from_after(v):
    if isinstance(v, bool) or v is None or v == "": return None
    try:
        if isinstance(v, (int, float)):
            if not math.isfinite(float(v)): return None
            dt = datetime(1899, 12, 30, tzinfo=UTC8) + timedelta(days=float(v))
            return dt.strftime("%Y-%m")
        s = str(v).strip()
        if not s: return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            dt = datetime.strptime(s, "%Y/%m/%d")
        if dt.tzinfo is None: dt = dt.replace(tzinfo=UTC8)
        return dt.astimezone(UTC8).strftime("%Y-%m")
    except (ValueError, OverflowError): return None


def _canon_store(v):
    s = _text(v)
    for key in STORE_ORDER:
        if s.casefold() == key.casefold(): return key
    return None


def _return_store(v):
    s = _text(v)
    if not s.casefold().startswith("walmart"): return None
    return AFTER_STORE_MAP.get(s.casefold())


def _empty(now, error, diagnostics=None):
    return {"ok": False, "platform": "Walmart", "error": error, "fetched_at": now.isoformat(), "last_success_at": None, "stale": False, "months": [], "teams": [], "walmart": {"shops": [], "totals": {}, "sku_month": [], "reasons": []}, "diagnostics": diagnostics or []}


def _sales_rows(records):
    """Flatten Bitable record envelopes to their fields for the pure aggregator."""
    return [record.get("fields") or {} for record in records or [] if isinstance(record, dict)]


def _sheet_values_calculated(token, spreadsheet_token, sheet_id, http=None):
    """Read evaluated cell values, not formula expressions, from a Feishu sheet."""
    http = http or feishu._http_json
    rng = urllib.parse.quote(sheet_id, safe="")
    url = "%s/sheets/v2/spreadsheets/%s/values/%s?valueRenderOption=FormattedValue" % (
        feishu._OPEN, urllib.parse.quote(spreadsheet_token, safe=""), rng)
    j = http(url, headers={"Authorization": "Bearer " + token})
    values = ((j.get("data") or {}).get("valueRange") or {}).get("values") or []
    width = max((len(row) for row in values), default=0)
    return [list(row) + [""] * (width - len(row)) for row in values]


def build_snapshot(sales_rows, tabs, now=None, pair_map=None):
    """纯聚合入口；tabs 是 {sheet_title: {header, walmart_rows}}。"""
    now = now or datetime.now(UTC8)
    diag = defaultdict(int)
    diagnostic_rows = []
    def note(code, title, row, sku, explanation):
        diag[code] += 1
        diagnostic_rows.append({"sheet": title, "row": row.get("_row"), "sku": sku, "reason": explanation})
    sales = defaultdict(float)
    sales_skus = defaultdict(set)
    months_set = set()
    for row in sales_rows or []:
        if not isinstance(row, dict) or not row:
            diag["sales_empty_row"] += 1; continue
        if _text(row.get("平台")) != "Walmart": continue
        store = _canon_store(row.get("店铺账号"))
        if not store:
            diag["unknown_sales_store"] += 1; continue
        sku = _text(row.get("仓库SKU"))
        month = _month_from_sales(row.get("月份（自然月）"))
        try: qty = float(row.get("销量"))
        except (TypeError, ValueError): qty = -1
        if not sku or not month or not math.isfinite(qty) or qty < 0:
            diag["invalid_sales_row"] += 1; continue
        sales[(store, sku, month)] += qty
        sales_skus[store].add(sku); months_set.add(month)

    returns = defaultdict(int)
    reason_counts = defaultdict(int)
    for title, sheet in (tabs or {}).items():
        match = SHEET_RE.fullmatch(str(title).strip())
        if not match: continue
        month_number = int(match.group(1))
        if not 1 <= month_number <= 12: continue
        header = sheet.get("header") or []
        has_reason = "内容要点-文本格式" in header
        for row in sheet.get("walmart_rows") or []:
            store_name = _text(row.get("店铺"))
            if not store_name.casefold().startswith("walmart"): continue
            store = _return_store(store_name)
            if not store:
                note("unknown_after_store", title, row, _text(row.get("退货退款商品SKU")), "Walmart 店铺名没有对应到已确认店铺"); continue
            sku = _text(row.get("退货退款商品SKU"))
            # 26.12 contains preformatted Walmart rows with no date or SKU.
            # Treat those blank templates as absent rather than as bad source data.
            if not sku and not _text(row.get("退货退款日期")): continue
            if not sku:
                note("return_missing_sku", title, row, "", "SKU 为空"); continue
            if _is_t01(sku, ""):
                note("t01_excluded", title, row, sku, "T01 款不计"); continue
            month = _month_from_after(row.get("退货退款日期"))
            if not month:
                note("return_invalid_date", title, row, sku, "退货退款日期无法解析"); continue
            reason_value = _text(row.get("内容要点-文本格式")) if has_reason else ""
            if reason_value and _looks_like_formula(reason_value):
                note("reason_formula_text", title, row, sku, "J 列返回公式文本，原因按未注明处理")
                reason_value = ""
            reason = reason_value or "未注明"
            # Attach to the closest prior month with sales for this store/SKU.
            candidate = month
            if sales.get((store, sku, candidate), 0) <= 0:
                prior = sorted(m for s, k, m in sales if s == store and k == sku and m <= month and sales[(s, k, m)] > 0)
                if not prior:
                    note("return_no_sales_month", title, row, sku, "当月及此前没有匹配销量月份"); continue
                candidate = prior[-1]
                diag["return_carried_forward"] += 1
                diagnostic_rows.append({"sheet": title, "row": row.get("_row"), "sku": sku, "reason": "无当月销量，顺延到 %s" % candidate})
            returns[(store, sku, candidate)] += 1
            reason_counts[(store, sku, candidate, reason)] += 1

    months = sorted(months_set)
    shops=[]; total_by_month={m:{"numerator":0,"denominator":0,"rate":None} for m in months}; sku_rows=[]; reason_rows=[]
    for store in STORE_ORDER:
        store_month={}; store_skus=sorted(sales_skus.get(store,set()))
        for month in months:
            denom=sum(q for (s,k,m),q in sales.items() if s==store and m==month)
            numer=sum(n for (s,k,m),n in returns.items() if s==store and m==month)
            store_month[month]={"numerator":numer,"denominator":denom,"rate":round(numer*100/denom,6) if denom else None}
            total_by_month[month]["numerator"] += numer; total_by_month[month]["denominator"] += denom
        for sku in store_skus:
            for month in months:
                denom=sales.get((store,sku,month),0); numer=returns.get((store,sku,month),0)
                if denom or numer:
                    sku_rows.append({"store":store,"sku":sku,"display_name":(pair_map or {}).get(sku, {}).get("display_name", ""),"month":month,"numerator":numer,"denominator":denom,"rate":round(numer*100/denom,6) if denom else None})
                    for (s,k,m,reason),count in reason_counts.items():
                        if (s,k,m)==(store,sku,month): reason_rows.append({"store":store,"sku":sku,"month":month,"reason":reason,"count":count})
        shops.append({"account":store,"display_name":store,"label":STORE_LABELS[store],"months":store_month,"sku_month":[r for r in sku_rows if r["store"]==store]})
    for m,cell in total_by_month.items(): cell["rate"]=round(cell["numerator"]*100/cell["denominator"],6) if cell["denominator"] else None
    diagnostics=[{"code":k,"count":v} for k,v in sorted(diag.items()) if v]
    return {"ok":True,"platform":"Walmart","fetched_at":now.isoformat(),"last_success_at":now.isoformat(),"current_month":now.strftime("%Y-%m"),"stale":False,"months":months,"teams":[{"name":"WALMART","shops":shops}],"walmart":{"shops":shops,"totals":total_by_month,"sku_month":sku_rows,"reasons":reason_rows,"diagnostic_rows":diagnostic_rows},"diagnostics":diagnostics}


def _read_live(token, http=None):
    fetch_fields(token,APP_TOKEN,SALES_TABLE_ID,http=http,required_fields={"平台":1,"店铺账号":1,"仓库SKU":1,"销量":2,"月份（自然月）":5})
    records,_=fetch_records(token,APP_TOKEN,SALES_TABLE_ID,http=http)
    sales=_sales_rows(records)
    tabs={}
    for sh in feishu._sheets_of(token,AFTERSALE_SPREADSHEET):
        title=_text(sh.get("title")); match=SHEET_RE.fullmatch(title)
        if not match: continue
        values=_sheet_values_calculated(token,AFTERSALE_SPREADSHEET,sh.get("sheet_id") or "",http=http)
        if not values: tabs[title]={"header":[],"walmart_rows":[]}; continue
        h=adapters.find_header_row(values[:15]); header=adapters.make_cols(values[h]); rows=[]
        for raw in values[h+1:]:
            row=adapters.row_to_dict(raw,header)
            if row and _text(row.get("店铺")).casefold().startswith("walmart"): rows.append(row)
        tabs[title]={"header":header,"walmart_rows":rows}
    return sales,tabs


def get_board(app_id, app_secret, *, refresh=False, now_fn=None, http=None, cache=None):
    now=(now_fn() if now_fn else datetime.now(UTC8)).astimezone(UTC8)
    cache=_CACHE if cache is None else cache
    key=(app_id,app_secret,APP_TOKEN,SALES_TABLE_ID,AFTERSALE_SPREADSHEET)
    entry=cache.get(key)
    if not refresh and entry and time.time()<entry.get("expires",0): return copy.deepcopy(entry["snapshot"])
    with _LOCK:
        entry=cache.get(key)
        if not refresh and entry and time.time()<entry.get("expires",0): return copy.deepcopy(entry["snapshot"])
        token=None
        try:
            token=feishu.get_tenant_token(app_id,app_secret)
            sales,tabs=_read_live(token,http=http)
            try:
                pair_map, _, _ = bitable_board.fetch_pairing(token, APP_TOKEN, http=http)
            except Exception:
                # Pairing names are presentation metadata only; an unavailable pairing table
                # must not change Walmart counts or block its snapshot.
                pair_map = {}
            snapshot=build_snapshot(sales,tabs,now,pair_map=pair_map)
            cache[key]={"snapshot":copy.deepcopy(snapshot),"expires":time.time()+CACHE_TTL}
            return copy.deepcopy(snapshot)
        except Exception as exc:
            msg=str(exc)[:300]
            if app_secret: msg=msg.replace(app_secret,"<凭证>")
            failed=_empty(now,"WALMART 数据读取失败："+msg)
            if entry and entry.get("snapshot"):
                stale=copy.deepcopy(entry["snapshot"]); stale["stale"]=True; stale["error"]=failed["error"]; return stale
            return failed
