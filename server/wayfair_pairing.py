# -*- coding: utf-8 -*-
"""Wayfair SKU mappings: authoritative total sheet with Bitable gap fill."""
from __future__ import annotations

import urllib.parse
from collections import defaultdict

from . import feishu
from .bitable_board import fetch_records

WIKI_NODE_TOKEN = "Evy4wUXTyiCPt1k0QNzc6ZlynOn"
SPREADSHEET_TOKEN = "IzTCsOdHKhwxTHtaLR0cSUD1nBh"
SHEET_ID = "A3ygmq"
APP_TOKEN = "EmsLbLeKSasY4ZsXhYocpwaInKj"
PAIR_TABLE_ID = "tbl6n6QymoJXDciu"


def _text(value):
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def read_total_rows(token, app_id, app_secret, http=None):
    """Read formatted values from the Wiki-linked spreadsheet."""
    http = http or feishu._http_json
    wiki_url = "%s/wiki/v2/spaces/get_node?token=%s" % (
        feishu._OPEN, urllib.parse.quote(WIKI_NODE_TOKEN, safe=""))
    wiki_result = http(wiki_url, headers={"Authorization": "Bearer " + token})
    node = (wiki_result.get("data") or {}).get("node") or {}
    obj_type, spreadsheet = node.get("obj_type") or "", node.get("obj_token") or ""
    if obj_type not in ("sheet", "spreadsheet"):
        raise ValueError("SKU 总表 Wiki 节点不是电子表格。")
    if not spreadsheet:
        raise ValueError("无法解析 SKU 总表的 Wiki 电子表格节点。")
    sheet = urllib.parse.quote(SHEET_ID, safe="")
    url = "%s/sheets/v2/spreadsheets/%s/values/%s?valueRenderOption=FormattedValue" % (
        feishu._OPEN, urllib.parse.quote(spreadsheet, safe=""), sheet)
    result = http(url, headers={"Authorization": "Bearer " + token})
    values = ((result.get("data") or {}).get("valueRange") or {}).get("values") or []
    width = max((len(row) for row in values), default=0)
    rows = [list(row) + [""] * (width - len(row)) for row in values]
    if not any(_text(row[index]) for row in rows for index in (1, 2) if len(row) > index):
        raise ValueError("SKU 总表没有可解析的 Wayfair SKU 键。")
    return rows


def build_pair_records(total_values, bitable_records):
    """Return normalized pair rows and diagnostics; total sheet wins by key."""
    total = defaultdict(list)
    names_by_sku = defaultdict(set)
    for row_number, raw in enumerate((total_values or [])[3:], 4):
        row = list(raw or []) + [""] * max(0, 5 - len(raw or []))
        keys = {_text(row[1]), _text(row[2])} - {""}
        name, sku = _text(row[3]), _text(row[4])
        if not sku:
            continue
        if name:
            names_by_sku[sku].add(name)
        for key in keys:
            total[key].append({"sku": sku, "name": name, "row": row_number})

    total_skus = {key: {row["sku"] for row in rows} for key, rows in total.items()}
    ambiguous = {
        key: sorted(skus) for key, skus in total_skus.items() if len(skus) > 1
    }
    total_keys = set(total)
    records = []
    map_conflicts = []
    name_conflicts = []
    accepted_by_key = {}
    for key, rows in total.items():
        skus = total_skus[key]
        if len(skus) != 1:
            continue
        sku = next(iter(skus))
        names = {row["name"] for row in rows if row["sku"] == sku and row["name"]}
        if not names:
            names = set(names_by_sku.get(sku, set()))
        name = " / ".join(sorted(names))
        accepted_by_key[key] = sku
        if len(names) > 1:
            name_conflicts.append({"key": key, "sku": sku, "names": sorted(names)})
        records.append({"fields": {
            "易仓SKU": sku,
            "SKU中文名称": name or key,
            "WF Part Number （整个SKU）": key,
            "_mapping_source": "total",
        }})

    fallback = defaultdict(list)
    for rec in bitable_records or []:
        fields = rec.get("fields") or {}
        key = _text(fields.get("WF Part Number （整个SKU）"))
        sku = _text(fields.get("易仓SKU"))
        name = _text(fields.get("SKU中文名称"))
        if key and sku and name and key not in total_keys:
            fallback[key].append((sku, name))
    for key, values in fallback.items():
        skus = {sku for sku, _ in values}
        if len(skus) > 1:
            ambiguous[key] = sorted(skus)
            continue
        sku = next(iter(skus))
        name = " / ".join(sorted({name for _sku, name in values}))
        records.append({"fields": {
            "易仓SKU": sku,
            "SKU中文名称": name,
            "WF Part Number （整个SKU）": key,
            "_mapping_source": "supplemental",
        }})

    for rec in bitable_records or []:
        fields = rec.get("fields") or {}
        key = _text(fields.get("WF Part Number （整个SKU）"))
        sku = _text(fields.get("易仓SKU"))
        if key in accepted_by_key and sku and sku != accepted_by_key[key]:
            map_conflicts.append({"key": key, "total_sku": accepted_by_key[key], "pairing_sku": sku})

    names_for_record_sku = defaultdict(set)
    total_source_skus = set()
    for rec in records:
        fields = rec["fields"]
        if fields.get("_mapping_source") == "total":
            total_source_skus.add(_text(fields.get("易仓SKU")))
        if _text(fields.get("SKU中文名称")):
            names_for_record_sku[_text(fields.get("易仓SKU"))].add(_text(fields.get("SKU中文名称")))
    for sku, names in names_for_record_sku.items():
        if len(names) <= 1 or sku == "SR-YJDXR240424-BE" or sku not in total_source_skus:
            continue
        name_conflicts.append({"sku": sku, "names": sorted(names)})
        combined = " / ".join(sorted(names))
        for rec in records:
            if _text(rec["fields"].get("易仓SKU")) == sku:
                rec["fields"]["SKU中文名称"] = combined

    return records, {
        "total_keys": len(total_keys),
        "supplemental_keys": sum(1 for key in fallback if key not in total_keys),
        "ambiguous": ambiguous,
        "mapping_conflicts": map_conflicts,
        "name_conflicts": name_conflicts,
    }


def fetch_pair_records(token, app_id, app_secret, http=None):
    total_values = read_total_rows(token, app_id, app_secret, http=http)
    bitable_records, _pages = fetch_records(token, APP_TOKEN, PAIR_TABLE_ID, http=http)
    records, diagnostics = build_pair_records(total_values, bitable_records)
    if diagnostics["total_keys"] == 0:
        raise ValueError("SKU 总表没有可解析的 Wayfair SKU 键。")
    return records, diagnostics, len(total_values), len(bitable_records)
