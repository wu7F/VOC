import unittest
import json
import re
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse
from unittest.mock import ANY, MagicMock, Mock, patch

from server import batch_aftersale, feishu
from server.batch_aftersale import build_dashboard, build_sku_dashboard, load_snapshot


class BatchAftersaleTests(unittest.TestCase):
    def setUp(self):
        self.orders = [
            {"订单号": "O1", "warehouse_order_code": "W1", "数据日期": "2026-08-01"},
            {"订单号": "O2", "warehouse_order_code": "W2", "数据日期": "2026-08-01"},
            {"订单号": "O2", "warehouse_order_code": "W3", "数据日期": "2026-08-01"},
        ]
        self.logs = [
            {"application_code": "订单签出", "ref_no": "W1", "receiving_code": "R1",
             "ibl_quantity_change": "-4", "数据日期": "2026-08-01", "warehouse_id": "91",
             "product_barcode": "S1"},
            {"application_code": "订单签出", "ref_no": "W2", "receiving_code": "R2",
             "ibl_quantity_change": "-2", "数据日期": "2026-08-01", "warehouse_id": "91",
             "product_barcode": "S2"},
            {"application_code": "订单签出", "ref_no": "W3", "receiving_code": "R3",
             "ibl_quantity_change": "-3", "数据日期": "2026-08-01", "warehouse_id": "91",
             "product_barcode": "S2"},
            {"application_code": "同步服务商库存", "ref_no": "W1", "receiving_code": "R1",
             "ibl_quantity_change": "50", "数据日期": "2026-08-01"},
        ]
        self.aftersales = [
            {"订单号": "O1", "售后日期": "2026-08-03", "SKU": "S1"},
            {"订单号": "O2", "售后日期": "2026-08-04", "SKU": "S2"},
            {"订单号": "NO_ORDER", "售后日期": "2026-08-05", "SKU": "S3"},
            {"订单号": "O1", "售后日期": "2026-07-31", "SKU": "S4"},
        ]

    def test_unique_pending_unassigned_and_estimate(self):
        default = build_dashboard(self.orders, self.logs, self.aftersales,
                                  {"R1": "ZJ2026-4-1", "R2": "PO-2"})
        self.assertEqual(default["summary"]["events"], 3)
        self.assertEqual(default["summary"]["uniquely_attributed"], 1)
        self.assertEqual(default["summary"]["pending_allocation"], 1)
        self.assertEqual(default["summary"]["unassignable"], 1)
        r1 = next(b for b in default["batches"] if b["receiving_code"] == "R1")
        self.assertEqual(r1["shipped_qty"], 4)
        self.assertEqual(r1["attributed"], 1)
        self.assertEqual(r1["po_status"], "待确认")
        self.assertEqual(next(b for b in default["batches"] if b["receiving_code"] == "R3")["po"], "未对应")
        estimated = build_dashboard(self.orders, self.logs, self.aftersales, {}, estimate=True)
        self.assertEqual(estimated["summary"]["estimated_fraction_total"], 1)
        self.assertEqual(sum(b["pending_estimate"] for b in estimated["batches"]), 1)

    def test_exact_sku_can_resolve_multi_receipt_order(self):
        self.aftersales[1]["SKU"] = "S2"
        self.logs[1]["product_barcode"] = "OTHER"
        result = build_dashboard(self.orders, self.logs, self.aftersales, {})
        self.assertEqual(result["summary"]["uniquely_attributed"], 2)
        self.assertEqual(result["summary"]["pending_allocation"], 0)

    def test_sku_dashboard_joins_order_to_ref_and_counts_outbound_qty(self):
        orders = [{"订单号": "AMZ-1", "warehouse_order_code": "W1", "数据日期": "2026-08-01"}]
        logs = [
            {"application_code": "订单签出", "ref_no": "W1", "receiving_code": "R1",
             "product_barcode": "SKU-1", "ibl_quantity_change": "-3", "数据日期": "2026-08-01"},
            {"application_code": "同步服务商库存", "ref_no": "W1", "receiving_code": "R1",
             "product_barcode": "SKU-1", "ibl_quantity_change": "99", "数据日期": "2026-08-01"},
            {"application_code": "采购入库", "ref_no": "", "receiving_code": "R1",
             "product_barcode": "SKU-1", "ibl_quantity_change": "5", "数据日期": "2026-08-01"},
        ]
        aftersales = [{"订单号": "AMZ-1", "售后日期": "2026-08-03", "易仓sku": "SKU-1"}]
        result = build_sku_dashboard(orders, logs, aftersales, {"R1": "PO-1"})
        self.assertEqual(result["summary"]["uniquely_attributed"], 1)
        row = result["batches"][0]
        self.assertEqual((row["po"], row["receiving_code"], row["product_sku"]),
                         ("PO-1", "R1", "SKU-1"))
        self.assertEqual(row["po_sku_count"], 1)
        self.assertIsNone(row["inbound_qty"])
        self.assertEqual(row["shipped_qty"], 3)
        self.assertEqual(row["sold_orders"], 1)
        self.assertEqual(row["aftersale_orders"], 1)
        self.assertEqual(row["rate"], 1)

    def test_wayfair_aftersale_uses_sales_ref_and_wayfair_platform_only(self):
        shared_reference = "shared-order-id"
        orders = [
            {"订单号": shared_reference, "warehouse_order_code": "W-AMZ",
             "平台": "amazon", "销售SKU": "SKU-1", "数据日期": "2026-08-01"},
            {"订单号": shared_reference, "warehouse_order_code": "W-WF",
             "平台": "wayfairnew", "销售SKU": "SKU-1", "数据日期": "2026-08-01"},
        ]
        logs = [
            {"application_code": "订单签出", "ref_no": "W-AMZ", "receiving_code": "R-AMZ",
             "product_barcode": "SKU-1", "ibl_quantity_change": "-2", "数据日期": "2026-08-01"},
            {"application_code": "订单签出", "ref_no": "W-WF", "receiving_code": "R-WF",
             "product_barcode": "SKU-1", "ibl_quantity_change": "-3", "数据日期": "2026-08-01"},
        ]
        aftersales = [
            {"订单号": shared_reference, "售后日期": "2026-08-02", "SKU": "SKU-1",
             "来源表": "wayfair"},
            {"订单号": shared_reference, "售后日期": "2026-08-02", "SKU": "SKU-1",
             "来源表": "amazon_1"},
        ]
        result = build_sku_dashboard(orders, logs, aftersales,
                                     {"R-AMZ": "PO-AMZ", "R-WF": "PO-WF"},
                                     shipment_pos={"PO-AMZ", "PO-WF"},
                                     wayfair_sales_order_numbers={shared_reference})
        attributed = {row["receiving_code"]: row["attributed"] for row in result["batches"]}
        self.assertEqual(attributed, {"R-AMZ": 1, "R-WF": 1})
        self.assertEqual([event["status"] for event in result["events"]], ["已归属", "已归属"])

        # A Wayfair aftersale number absent from its sales table must not fall
        # through to an Amazon row even when the text order number is identical.
        result = build_sku_dashboard(orders, logs, [aftersales[0]],
                                     {"R-AMZ": "PO-AMZ", "R-WF": "PO-WF"},
                                     shipment_pos={"PO-AMZ", "PO-WF"},
                                     wayfair_sales_order_numbers=set())
        self.assertEqual(result["summary"]["uniquely_attributed"], 0)
        self.assertEqual(result["summary"]["unassignable"], 1)

    def test_sku_dashboard_does_not_guess_inbound_from_inventory_sync(self):
        result = build_sku_dashboard(
            [{"订单号": "O", "warehouse_order_code": "W", "数据日期": "2026-08-01"}],
            [{"application_code": "订单签出", "ref_no": "W", "receiving_code": "R",
              "product_barcode": "S", "ibl_quantity_change": "-2", "数据日期": "2026-08-01"},
             {"application_code": "同步服务商库存", "receiving_code": "R", "product_barcode": "S",
              "ibl_quantity_change": "50", "数据日期": "2026-08-01"}],
            [{"订单号": "O", "售后日期": "2026-08-02", "SKU": "S"}], {},)
        self.assertIsNone(result["batches"][0]["inbound_qty"])

    def test_snapshot_replay_counts_and_no_personal_fields(self):
        result = load_snapshot("/tmp/batch-aftersale-snapshot")
        self.assertEqual(result["summary"]["batches"], 7890)
        self.assertEqual(result["summary"]["uniquely_attributed"], 451)
        self.assertEqual(result["summary"]["pending_allocation"], 5)
        self.assertEqual(result["summary"]["unassignable"], 69)
        review = [b for b in result["batches"] if b["po"] in ("ZJ2026-4-1", "ZN2026-7-6")]
        self.assertEqual(len(review), 3)
        self.assertTrue(all(b["po_status"] == "待确认" for b in review))
        serialized = repr(result)
        self.assertNotIn("user_name", serialized)
        self.assertNotIn("user_id", serialized)
        self.assertNotIn("address", serialized.lower())

    def test_sheet_values_are_read_in_bounded_ordered_chunks(self):
        rows = [[f"row-{i}", str(i)] for i in range(1, 4121)]
        calls = []

        def fake_get(url, *, headers):
            encoded = urlparse(url).path.split("/values/")[1]
            range_name = unquote(encoded)
            match = re.fullmatch(r"Synthetic!A(\d+):B(\d+)", range_name)
            self.assertIsNotNone(match, range_name)
            start, end = map(int, match.groups())
            calls.append((start, end))
            return {"data": {"revision": 7, "valueRange": {"values": rows[start - 1:end]}}}

        with patch.object(feishu, "_http_json", side_effect=fake_get):
            actual = batch_aftersale._sheet_values_chunked(
                "token", "spreadsheet", {
                    "sheet_id": "Synthetic",
                    "grid_properties": {"row_count": len(rows), "column_count": 2},
                })

        self.assertEqual(batch_aftersale.READ_CHUNK_ROWS, 2000)
        self.assertEqual(calls, [(1, 2000), (2001, 4000), (4001, 4120)])
        self.assertEqual(len(actual), len(rows))
        self.assertEqual(actual, rows)

    def test_sheet_values_stop_after_an_empty_block_on_a_large_grid(self):
        calls = []

        def fake_get(url, *, headers):
            range_name = unquote(urlparse(url).path.split("/values/")[1])
            match = re.fullmatch(r"Synthetic!A(\d+):B(\d+)", range_name)
            start, end = map(int, match.groups())
            calls.append((start, end))
            if start == 1:
                values = [["header", "value"], ["row-2", "2"], ["row-3", "3"], ["row-4", "4"]]
            elif start == 5:
                values = [["row-5", "5"], ["row-6", "6"]]
            else:
                values = []
            return {"data": {"revision": 12, "valueRange": {"values": values}}}

        with (patch.object(batch_aftersale, "READ_CHUNK_ROWS", 4),
              patch.object(feishu, "_http_json", side_effect=fake_get)):
            actual = batch_aftersale._sheet_values_chunked(
                "token", "spreadsheet", {
                    "sheet_id": "Synthetic",
                    "grid_properties": {"row_count": 100000, "column_count": 2},
                })

        self.assertEqual(calls, [(1, 4), (5, 8), (9, 12)])
        self.assertEqual(len(actual), 8)
        self.assertEqual(actual[0], ["header", "value"])
        self.assertEqual(actual[5], ["row-6", "6"])
        self.assertEqual(actual[7], ["", ""])

    def test_sheet_values_preserve_internal_blank_rows_before_stopping(self):
        calls = []

        def fake_get(url, *, headers):
            range_name = unquote(urlparse(url).path.split("/values/")[1])
            start = int(re.search(r"!A(\d+):", range_name).group(1))
            calls.append(start)
            values = [["header", "value"], ["row-2", "2"], [], ["row-4", "4"]] if start == 1 else []
            return {"data": {"revision": 12, "valueRange": {"values": values}}}

        with (patch.object(batch_aftersale, "READ_CHUNK_ROWS", 4),
              patch.object(feishu, "_http_json", side_effect=fake_get)):
            actual = batch_aftersale._sheet_values_chunked(
                "token", "spreadsheet", {
                    "sheet_id": "Synthetic",
                    "grid_properties": {"row_count": 10000, "column_count": 2},
                })

        self.assertEqual(calls, [1, 5])
        self.assertEqual(len(actual), 4)
        self.assertEqual(actual[1], ["row-2", "2"])
        self.assertEqual(actual[2], ["", ""])
        self.assertEqual(actual[3], ["row-4", "4"])

    def test_sheet_values_restore_omitted_trailing_blank_rows_per_chunk(self):
        calls = []

        def fake_get(url, *, headers):
            range_name = unquote(urlparse(url).path.split("/values/")[1])
            match = re.fullmatch(r"Synthetic!A(\d+):B(\d+)", range_name)
            start, end = map(int, match.groups())
            calls.append((start, end))
            # Feishu omits the trailing blank cells/rows within each requested range.
            values = [[f"row-{i}", str(i)] for i in range(start, min(end, start + 2) + 1)]
            return {"data": {"revision": 7, "valueRange": {"values": values}}}

        with (patch.object(batch_aftersale, "READ_CHUNK_ROWS", 4),
              patch.object(feishu, "_http_json", side_effect=fake_get)):
            actual = batch_aftersale._sheet_values_chunked(
                "token", "spreadsheet", {
                    "sheet_id": "Synthetic",
                    "grid_properties": {"row_count": 8, "column_count": 2},
                })

        self.assertEqual(calls, [(1, 4), (5, 8)])
        self.assertEqual(len(actual), 8)
        self.assertEqual(actual[0], ["row-1", "1"])
        self.assertEqual(actual[2], ["row-3", "3"])
        self.assertEqual(actual[3], ["", ""])
        self.assertEqual(actual[4], ["row-5", "5"])
        self.assertEqual(actual[7], ["", ""])

    def test_sheet_values_reject_a_mixed_revision_snapshot(self):
        revisions = iter((10, 11))

        def fake_get(url, *, headers):
            return {"data": {"revision": next(revisions), "valueRange": {"values": []}}}

        with (patch.object(batch_aftersale, "READ_CHUNK_ROWS", 2),
              patch.object(feishu, "_http_json", side_effect=fake_get)):
            with self.assertRaisesRegex(feishu.FeishuError, "发生变化"):
                batch_aftersale._sheet_values_chunked(
                    "token", "spreadsheet", {
                        "sheet_id": "Synthetic",
                        "grid_properties": {"row_count": 3, "column_count": 2},
                    })

    def test_projected_stream_drops_unneeded_contact_columns(self):
        values = [["订单号", "数据日期", "客户邮箱"],
                  ["O-1", "2026-08-02", "person@example.test"],
                  ["", "", ""]]
        calls = []

        def fake_get(url, *, headers):
            name = unquote(urlparse(url).path.split("/values/")[1])
            calls.append(name)
            return {"data": {"revision": 3, "valueRange": {"values": values}}}

        stats = {}
        with (patch.object(batch_aftersale, "READ_CHUNK_ROWS", 3),
              patch.object(batch_aftersale, "REQUEST_INTERVAL_SECONDS", 0),
              patch.object(feishu, "_http_json", side_effect=fake_get)):
            rows = list(batch_aftersale._iter_projected_rows(
                "token", "spreadsheet", {
                    "sheet_id": "Synthetic",
                    "grid_properties": {"row_count": 3, "column_count": 3},
                }, ("订单号", "数据日期"), ("数据日期",), stats))

        self.assertEqual(rows, [{"订单号": "O-1", "数据日期": "2026-08-02"}])
        self.assertEqual(stats["parseable_date_rows"], 1)
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(calls, ["Synthetic!A1:C3"])

    def test_shipment_reader_requests_only_po_and_receipt_columns(self):
        sheet = {"sheet_id": "Shipment", "grid_properties": {"row_count": 4, "column_count": 37}}
        calls = []

        def fake_get(url, *, headers):
            range_name = unquote(urlparse(url).path.split("/values/")[1])
            calls.append(range_name)
            cells = {"Shipment!C1:C4": [["PO#"], ["PO-1"], [""], [""]],
                     "Shipment!AK1:AK4": [["易仓入库单号"], ["R12345678"], ["R87654321"], [""]]}
            return {"data": {"revision": 5, "valueRange": {"values": cells[range_name]}}}

        with (patch.object(batch_aftersale, "REQUEST_INTERVAL_SECONDS", 0),
              patch.object(feishu, "_http_json", side_effect=fake_get)):
            chunks = list(batch_aftersale._iter_sheet_column_pair_chunks(
                "token", "spreadsheet", sheet))

        self.assertEqual(calls, ["Shipment!C1:C4", "Shipment!AK1:AK4"])
        self.assertEqual(chunks[0][2][1], ["PO-1", "R12345678"])
        self.assertEqual(chunks[0][2][2], ["", "R87654321"])

    def test_saved_api_never_starts_a_live_read(self):
        from server import app as app_module

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(app_module, "BASE", Path(tmp)), \
             patch.object(batch_aftersale, "_build_live_snapshot", side_effect=AssertionError("must not fetch")):
            response = app_module.api_batch_aftersale()

        self.assertFalse(response["ok"])
        self.assertIn("更新数据", response["error"])

    def test_batch_aftersale_view_script_has_static_route(self):
        from server import app as app_module

        route = next(route for route in app_module.app.routes
                     if getattr(route, "path", None) == "/batch-aftersale-view.js")
        self.assertIs(route.endpoint, app_module.batch_aftersale_view_js)
        response = app_module.batch_aftersale_view_js()
        self.assertEqual(response.media_type, "application/javascript")
        self.assertEqual(Path(response.path).name, "batch-aftersale-view.js")
        self.assertTrue(Path(response.path).is_file())

    def test_live_snapshot_records_privacy_safe_read_diagnostics(self):
        order_sheets = [
            {"sheet_id": "SgTdu", "title": "orders", "grid_properties": {"row_count": 3, "column_count": 20}},
        ]
        log_sheets = [
            {"sheet_id": batch_aftersale.LOG_SHEET_ID, "title": "logs",
             "grid_properties": {"row_count": 2, "column_count": 15}},
        ]
        projected = {
            "orders": [{"订单号": "O1", "warehouse_order_code": "WOC1", "平台": "amazon",
                        "数据日期": "2026-08-01"}],
            "logs": [
                {"ref_no": "WOC1", "receiving_code": "R1", "application_code": "订单签出",
                 "ibl_quantity_change": "-1", "product_barcode": "SKU1", "数据日期": "2026-08-01"},
                {"ref_no": "WOC1", "receiving_code": "R2", "application_code": "订单签出",
                 "ibl_quantity_change": "-2", "product_barcode": "SKU1", "数据日期": "2026-08-01"},
            ],
        }

        def fake_rows(_token, _spreadsheet, sheet, columns, _date_keys, stats, **_kwargs):
            name = "orders" if columns == batch_aftersale.ORDER_COLUMNS else "logs"
            stats.update({"rows_read": len(projected[name]), "parseable_date_rows": len(projected[name]),
                          "requests": 1, "grid_rows_scanned": 2,
                          "grid_rows": sheet["grid_properties"]["row_count"],
                          "grid_columns": sheet["grid_properties"]["column_count"]})
            yield from projected[name]

        def fake_spreadsheet(wiki, *_credentials):
            return "orders-doc" if wiki.startswith("EGDF") else "logs-doc"

        def fake_aftersale(_token, table, label, *_args, **_kwargs):
            order_no = "O1" if label != "wayfair" else "WF1"
            return ([{"订单号": order_no, "售后日期": "2026-08-02",
                      "SKU": "SKU1", "易仓sku": "SKU1", "来源表": label}],
                    {"records_read": 1, "order_number_rows": 1, "distinct_order_numbers": 1,
                     "parseable_date_rows": 1,
                     "sample_shapes": [{"length": 2, "prefix_pattern": "AA"}],
                     "order_numbers": {order_no}})

        shipment_diagnostics = {"rows_read": 9, "columns_read": 4,
                                "po_mapping_count": 7, "requests": 9,
                                "shipment_po_count": 1, "po_sku_count": 1,
                                "quantity_anomaly_rows": 0,
                                "ak_with_po_empty_row_count": 0,
                                "ak_multiple_po_count": 0}
        shipment_data = {"receipt_to_po": {"R1": "PO1", "R2": "PO1"},
                         "po_receipt_sku_qty": {("PO1", "R1", "sku1"): 8,
                                                 ("PO1", "R2", "sku1"): 13},
                         "po_sku_qty": {("PO1", "sku1"): 21},
                         "po_inbound_qty": {"PO1": 21},
                         "shipment_pos": {"PO1"},
                         "po_sku_keys": {("PO1", "sku1")}}
        with (patch.object(feishu, "get_tenant_token", return_value="tenant"),
              patch.object(batch_aftersale, "_spreadsheet_from_wiki", side_effect=fake_spreadsheet),
              patch.object(feishu, "_sheets_of", side_effect=lambda _token, doc: order_sheets if doc == "orders-doc" else log_sheets),
              patch.object(batch_aftersale, "_find_orders_sheet", return_value=order_sheets[0]),
              patch.object(batch_aftersale, "_iter_projected_rows", side_effect=fake_rows),
              patch.object(batch_aftersale, "_fetch_aftersale_bitable_table",
                           side_effect=fake_aftersale),
              patch.object(batch_aftersale, "_fetch_wayfair_sales_order_numbers",
                           return_value=({"WF1"}, {"records_read": 1, "order_number_rows": 1,
                                               "empty_order_number_rows": 0,
                                               "distinct_order_numbers": 1,
                                               "sample_shapes": [], "fields_checked": ["订单编号"],
                                               "pages": 1, "elapsed_seconds": 0})),
              patch.object(batch_aftersale.wayfair_pairing, "fetch_pair_records",
                           return_value=([], {}, 184, 78)),
              patch.object(batch_aftersale, "_shipment_data",
                           side_effect=lambda _app, _secret, target, **_kwargs: (target.update(shipment_diagnostics) or shipment_data))):
            result = batch_aftersale._build_live_snapshot("id", "secret")

        diagnostics = result["diagnostics"]
        self.assertEqual(diagnostics["tables"]["orders"]["parseable_date_rows"], 1)
        self.assertEqual(diagnostics["tables"]["logs"]["parseable_date_rows"], 2)
        self.assertEqual(diagnostics["aftersale_tables"]["amazon_1"]["parseable_date_rows"], 1)
        self.assertEqual(diagnostics["order_log_ref_intersection_count"], 0)
        self.assertEqual(diagnostics["warehouse_order_code_log_ref_intersection_count"], 1)
        self.assertEqual(diagnostics["orders"]["rows_read"], 1)
        self.assertEqual(diagnostics["orders"]["warehouse_order_code_rows"], 1)
        self.assertEqual(diagnostics["orders"]["warehouse_order_code_log_ref_intersection_count"], 1)
        self.assertEqual(diagnostics["aftersale_tables"]["amazon_1"]["intersection_eccang_order_numbers"], 1)
        self.assertEqual(diagnostics["aftersale_tables"]["amazon_1"]["intersection_via_eccang_to_log_ref_no"], 1)
        self.assertEqual(diagnostics["aftersale_tables"]["wayfair"]["intersection_wayfair_sales_order_numbers"], 1)
        self.assertEqual(diagnostics["aftersale_tables"]["wayfair"]["intersection_eccang_order_numbers"], 0)
        self.assertEqual(diagnostics["wayfair_sales"]["intersection_wayfair_sales_eccang_reference_numbers"], 0)
        self.assertEqual(diagnostics["shipment"]["rows_read"], 9)
        self.assertEqual(diagnostics["shipment"]["columns_read"], 4)
        self.assertEqual(diagnostics["shipment"]["po_mapping_count"], 7)
        self.assertEqual(diagnostics["shipment"]["shipment_po_count"], 1)
        self.assertEqual(diagnostics["shipment"]["sku_match_count"], 1)
        quantities_by_receipt = {row["receiving_code"]: row["inbound_qty"]
                                 for row in result["views"]["default"]["batches"]}
        self.assertEqual(quantities_by_receipt, {"R1": 8, "R2": 13})
        self.assertTrue(all(row["po_sku_inbound_qty"] == 21 and row["po_inbound_total_qty"] == 21
                            for row in result["views"]["default"]["batches"]))
        self.assertTrue(all("inbound_qty_scope" not in row
                            for row in result["views"]["default"]["batches"]))
        self.assertEqual(diagnostics["logs"]["application_code_counts"], {"订单签出": 2})
        self.assertNotIn("O1", repr(diagnostics))
        self.assertEqual(result["views"]["default"]["batches"][0]["product_sku"], "SKU1")
        json.dumps(result)

    def test_orders_sheet_selection_uses_required_headers_instead_of_stale_sheet_id(self):
        sheets = [
            {"sheet_id": "SgTdu", "title": "旧售后表", "grid_properties": {"row_count": 525, "column_count": 4}},
            {"sheet_id": "real-orders", "title": "易仓订单", "grid_properties": {"row_count": 25129, "column_count": 20}},
        ]
        headers = {
            "SgTdu": {"订单号", "售后日期"},
            "real-orders": {"订单号", "warehouse_order_code", "销售SKU"},
        }
        with patch.object(batch_aftersale, "_sheet_header", side_effect=lambda _token, _doc, sheet, _progress=None: headers[sheet["sheet_id"]]):
            chosen = batch_aftersale._find_orders_sheet("tenant", "orders-doc", sheets)
        self.assertEqual(chosen["sheet_id"], "real-orders")

    def test_orders_sheet_selection_fails_clearly_when_required_headers_missing(self):
        sheets = [{"sheet_id": "SgTdu", "title": "售后表", "grid_properties": {"row_count": 525, "column_count": 4}}]
        with (patch.object(batch_aftersale, "_sheet_header", return_value={"订单号", "售后日期"}),
              self.assertRaisesRegex(feishu.FeishuError, "warehouse_order_code")):
            batch_aftersale._find_orders_sheet("tenant", "orders-doc", sheets)

    def test_shipment_data_reads_b_c_e_and_ak_with_po_fill_down_and_counts_bad_qty(self):
        from urllib.parse import urlparse
        sheet = {"sheet_id": "Ship", "title": "shipment",
                 "grid_properties": {"row_count": 9, "column_count": 37}}
        ranges = {
            "Ship!B1:C9": [["SKU", "PO#"], ["S0", ""], ["S1", "PO-1"], ["S1", ""],
                           ["S2", ""], ["NO-PO", "PO-2"], ["S3", "PO-3"], ["S4", ""], ["", "PO-1"]],
            "Ship!E1:E9": [["数量"], ["7"], ["10"], ["5"], ["bad"], ["4"], ["2"], ["1"], ["6"]],
            "Ship!AK1:AK9": [["入库单号"], ["R66666666"], ["R11111111"], ["R22222222"],
                             ["R44444444"], ["R33333333"], ["R33333333"], ["R55555555"], [""]],
        }

        def fake_get(url, *, headers):
            range_name = unquote(urlparse(url).path.split("/values/")[1])
            return {"data": {"revision": 1, "valueRange": {"values": ranges[range_name]}}}

        with (patch.object(batch_aftersale, "SHIPMENT_SHEETS", ("https://x/sheets/doc?sheet=Ship",)),
              patch.object(feishu, "get_tenant_token", return_value="token"),
              patch.object(feishu, "parse_feishu_url", return_value={"token": "doc", "sheet_id": "Ship"}),
              patch.object(feishu, "_sheets_of", return_value=[sheet]),
              patch.object(feishu, "_http_json", side_effect=fake_get),
              patch.object(batch_aftersale, "REQUEST_INTERVAL_SECONDS", 0)):
            diagnostics = {}
            result = batch_aftersale._shipment_data("id", "secret", diagnostics)

        self.assertEqual(result["shipment_pos"], {"PO-1", "PO-2", "PO-3"})
        self.assertEqual(result["po_receipt_sku_qty"], {
            ("PO-1", "R11111111", "s1"): 10.0,
            ("PO-1", "R22222222", "s1"): 5.0,
            ("PO-2", "R33333333", "no-po"): 4.0,
            ("PO-3", "R33333333", "s3"): 2.0,
            ("PO-3", "R55555555", "s4"): 1.0,
        })
        self.assertEqual(result["po_sku_qty"], {
            ("PO-1", "s1"): 15.0,
            ("PO-2", "no-po"): 4.0,
            ("PO-3", "s3"): 2.0,
            ("PO-3", "s4"): 1.0,
        })
        self.assertEqual(result["po_inbound_qty"], {"PO-1": 21.0, "PO-2": 4.0, "PO-3": 3.0})
        self.assertEqual(result["receipt_to_po"], {"R11111111": "PO-1", "R22222222": "PO-1",
                                                    "R33333333": "PO-3", "R44444444": "PO-1",
                                                    "R55555555": "PO-3"})
        self.assertEqual(diagnostics["shipment_po_count"], 3)
        self.assertEqual(diagnostics["po_sku_count"], 5)
        self.assertEqual(diagnostics["quantity_anomaly_rows"], 3)
        self.assertEqual(diagnostics["ak_with_po_empty_row_count"], 1)
        self.assertEqual(diagnostics["ak_multiple_po_count"], 1)
        self.assertNotIn("multi_receipt_po_sku_count", diagnostics)

    def test_sku_dashboard_filters_to_shipment_pos_and_reports_before_after(self):
        orders = [
            {"订单号": "O1", "warehouse_order_code": "W1", "销售SKU": "S1", "数据日期": "2026-08-02"},
            {"订单号": "O2", "warehouse_order_code": "W2", "销售SKU": "S2", "数据日期": "2026-08-02"},
        ]
        logs = [
            {"application_code": "订单签出", "ref_no": "W1", "receiving_code": "R1", "product_barcode": "S1", "ibl_quantity_change": "-2", "数据日期": "2026-08-02"},
            {"application_code": "订单签出", "ref_no": "W2", "receiving_code": "R2", "product_barcode": "S2", "ibl_quantity_change": "-3", "数据日期": "2026-08-02"},
        ]
        aftersales = [
            {"订单号": "O1", "售后日期": "2026-08-03", "SKU": "S1"},
            {"订单号": "O2", "售后日期": "2026-08-03", "SKU": "S2"},
        ]
        result = build_sku_dashboard(orders, logs, aftersales, {"R1": "PO-1", "R2": "PO-2"},
                                     shipment_pos={"PO-1"},
                                     po_receipt_sku_inbound_qty={("PO-1", "R1", "s1"): 12})
        self.assertEqual([row["po"] for row in result["batches"]], ["PO-1"])
        self.assertEqual(result["batches"][0]["inbound_qty"], 12)
        self.assertEqual(result["summary_before_po_filter"]["uniquely_attributed"], 2)
        self.assertEqual(result["summary_after_po_filter"]["uniquely_attributed"], 1)
        self.assertEqual(result["filtered_out_aftersales"], 1)
        self.assertEqual(result["summary"]["batches"], 1)

    def test_sku_dashboard_uses_own_receipt_quantity_for_same_po_and_sku(self):
        orders = [
            {"订单号": "O1", "warehouse_order_code": "W1", "销售SKU": "S1", "数据日期": "2026-08-02"},
            {"订单号": "O2", "warehouse_order_code": "W2", "销售SKU": "S1", "数据日期": "2026-08-02"},
            {"订单号": "O3", "warehouse_order_code": "W3", "销售SKU": "S1", "数据日期": "2026-08-02"},
        ]
        logs = [
            {"application_code": "订单签出", "ref_no": "W1", "receiving_code": "R11111111",
             "product_barcode": "S1", "ibl_quantity_change": "-2", "数据日期": "2026-08-02"},
            {"application_code": "订单签出", "ref_no": "W2", "receiving_code": "R22222222",
             "product_barcode": "S1", "ibl_quantity_change": "-3", "数据日期": "2026-08-02"},
            {"application_code": "订单签出", "ref_no": "W3", "receiving_code": "R33333333",
             "product_barcode": "S1", "ibl_quantity_change": "-1", "数据日期": "2026-08-02"},
        ]
        result = build_sku_dashboard(
            orders, logs, [], {"R11111111": "PO-1", "R22222222": "PO-1",
                               "R33333333": "PO-1"},
            po_receipt_sku_inbound_qty={
                ("PO-1", "R11111111", "s1"): 11,
                ("PO-1", "R22222222", "s1"): 22,
            },
            shipment_pos={"PO-1"})
        quantities = {row["receiving_code"]: row["inbound_qty"] for row in result["batches"]}
        self.assertEqual(quantities, {"R11111111": 11, "R22222222": 22, "R33333333": None})

    def test_po_order_metrics_deduplicate_orders_and_separate_platforms(self):
        orders = [
            {"订单号": "SAME", "warehouse_order_code": "WA1", "销售SKU": "S1", "平台": "amazon", "数据日期": "2026-08-02"},
            {"订单号": "SAME", "warehouse_order_code": "WA2", "销售SKU": "S1", "平台": "amazon", "数据日期": "2026-08-02"},
            {"订单号": "SAME", "warehouse_order_code": "WW", "销售SKU": "S1", "平台": "wayfairnew", "数据日期": "2026-08-02"},
            {"订单号": "A2", "warehouse_order_code": "WA3", "销售SKU": "S1", "平台": "amazon", "数据日期": "2026-08-02"},
            {"订单号": "S3", "warehouse_order_code": "WS", "销售SKU": "S1", "平台": "shein", "数据日期": "2026-08-02"},
        ]
        logs = [
            {"application_code": "订单签出", "ref_no": woc, "receiving_code": receipt,
             "product_barcode": "S1", "ibl_quantity_change": "-1", "数据日期": "2026-08-02"}
            for woc, receipt in (("WA1", "RA1"), ("WA2", "RA2"), ("WA3", "RA3"), ("WW", "RW"), ("WS", "RS"))
        ]
        logs.append({"application_code": "订单签出", "ref_no": "NO-ORDER-MATCH",
                     "receiving_code": "R-UNMATCHED", "product_barcode": "S1",
                     "ibl_quantity_change": "-1", "数据日期": "2026-08-02"})
        aftersales = [
            {"订单号": "SAME", "售后日期": "2026-08-03", "SKU": "S1", "来源表": "amazon_1"},
            {"订单号": "SAME", "售后日期": "2026-08-04", "SKU": "S1", "来源表": "amazon_2"},
            {"订单号": "SAME", "售后日期": "2026-08-03", "SKU": "S1", "来源表": "wayfair"},
        ]
        result = build_sku_dashboard(orders, logs, aftersales,
            {"RA1": "PO-A", "RA2": "PO-B", "RA3": "PO-A", "RW": "PO-W", "RS": "PO-A"},
            shipment_pos={"PO-A", "PO-B", "PO-W"},
            wayfair_sales_order_numbers={"SAME"})
        by_receipt = {row["receiving_code"]: row for row in result["batches"]}
        self.assertEqual(by_receipt["RA1"]["platform_metrics"]["amazon"],
                         {"sold_orders": 2, "aftersale_orders": 1, "rate": 0.5})
        self.assertEqual(by_receipt["RA1"]["rate"],
                         by_receipt["RA1"]["aftersale_orders"] / by_receipt["RA1"]["sold_orders"])
        self.assertEqual(by_receipt["RA1"]["sold_orders"], 2)
        self.assertEqual(by_receipt["RA1"]["aftersale_orders"], 1)
        self.assertEqual(by_receipt["RA1"]["other_platform_sold_orders"], 1)
        self.assertEqual(by_receipt["RA2"]["platform_metrics"]["amazon"]["sold_orders"], 1)
        self.assertEqual(by_receipt["RW"]["platform_metrics"]["wayfairnew"]["aftersale_orders"], 1)
        self.assertEqual(by_receipt["RA1"]["sku_sold_orders"], 2)
        self.assertEqual(by_receipt["RA1"]["sku_aftersale_orders"], 1)
        self.assertEqual(by_receipt["RA1"]["sku_rate"], 0.5)
        self.assertEqual(by_receipt["RA1"]["sku_rate"],
                         by_receipt["RA1"]["sku_aftersale_orders"] / by_receipt["RA1"]["sku_sold_orders"])
        self.assertEqual(by_receipt["RA1"]["sku_other_platform_sold_orders"], 1)
        self.assertEqual(by_receipt["RA2"]["sku_sold_orders"], 1)
        self.assertEqual(by_receipt["RA2"]["sku_aftersale_orders"], 1)
        self.assertEqual(by_receipt["RW"]["sku_sold_orders"], 1)
        self.assertEqual(by_receipt["RW"]["sku_aftersale_orders"], 1)
        self.assertEqual(by_receipt["RA1"]["sku_sold_orders"] + by_receipt["RA2"]["sku_sold_orders"], 3,
                         "per-PO SKU counts reconcile to the distinct PO-level orders across both views")
        self.assertEqual(result["diagnostics"]["outbound_order_unmatched_rows"], 1)
        self.assertEqual(result["diagnostics"]["outbound_order_unmatched_distinct_ref_no"], 1)

    def test_pairing_name_lookup_uses_total_and_failure_propagates(self):
        dashboard = {"batches": [{"product_sku": "SKU-1", "sold_orders": 4, "aftersale_orders": 1},
                                 {"product_sku": "SKU-2", "sold_orders": 2, "aftersale_orders": 0}]}
        paired = [
            {"fields": {"易仓SKU": "SKU-1", "SKU中文名称": "中文产品"}},
            {"fields": {"易仓SKU": "SKU-2", "SKU中文名称": ""}},
        ]
        with patch.object(batch_aftersale.wayfair_pairing, "fetch_pair_records", return_value=(paired, {}, 184, 78)):
            names = batch_aftersale._optional_sku_display_names("token", "app", "secret")
        batch_aftersale._attach_sku_display_names(dashboard, names)
        self.assertEqual([row["display_name"] for row in dashboard["batches"]], ["中文产品", ""])
        self.assertEqual([(row["sold_orders"], row["aftersale_orders"]) for row in dashboard["batches"]],
                         [(4, 1), (2, 0)])

        with patch.object(batch_aftersale.wayfair_pairing, "fetch_pair_records", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                batch_aftersale._optional_sku_display_names("token", "app", "secret")
            names, warning = batch_aftersale._read_sku_display_names("token", "app", "secret")
        self.assertEqual(names, {})
        self.assertEqual(warning, "SKU 名称读取失败")

    def test_component_alias_orders_are_union_deduplicated_per_po(self):
        canonical, component = "LAYJMZPG02CR-2L", "LAYJMZPG02CR-2R"
        orders = [
            {"订单号": "O1", "warehouse_order_code": "W1", "销售SKU": canonical,
             "平台": "amazon", "数据日期": "2026-08-02"},
            {"订单号": "O1", "warehouse_order_code": "W2", "销售SKU": component,
             "平台": "amazon", "数据日期": "2026-08-02"},
        ]
        logs = [
            {"application_code": "订单签出", "ref_no": woc, "receiving_code": receipt,
             "product_barcode": sku, "ibl_quantity_change": "-1", "数据日期": "2026-08-02"}
            for woc, receipt, sku in (("W1", "R1", canonical), ("W2", "R2", component))
        ]
        aftersales = [{"订单号": "O1", "售后日期": "2026-08-03", "SKU": component,
                       "来源表": "amazon_1"}]
        result = build_sku_dashboard(orders, logs, aftersales, {"R1": "PO-1", "R2": "PO-1"},
                                     shipment_pos={"PO-1"})
        self.assertEqual({row["product_sku"] for row in result["batches"]}, {canonical})
        self.assertEqual({row["sku_sold_orders"] for row in result["batches"]}, {1})
        self.assertEqual({row["sku_aftersale_orders"] for row in result["batches"]}, {1})
        self.assertEqual(result["batches"][0]["sold_orders"], 1)
        self.assertEqual(result["batches"][0]["aftersale_orders"], 1)

    def test_bitable_aftersale_reader_validates_order_field_and_drops_other_fields(self):
        from server import bitable_board
        payload = {"data": {"items": [
            {"record_id": "r1", "fields": {"订单号": "123-4567890123", "日期": 1798761600000,
                "SKU": "S-1", "姓名": "private-name", "地址": "private-address"}},
        ], "has_more": False}}
        with (patch.object(batch_aftersale, "REQUEST_INTERVAL_SECONDS", 0),
              patch.object(bitable_board, "fetch_fields", return_value={"订单号": {"type": 1}, "日期": {"type": 5}, "SKU": {"type": 1}}) as fields,
              patch.object(feishu, "_http_json", return_value=payload)):
            rows, diagnostics = batch_aftersale._fetch_aftersale_bitable_table(
                "token", "table", "amazon_1", "日期", ("SKU", "易仓sku"))
        fields.assert_called_once()
        self.assertEqual(rows[0]["订单号"], "123-4567890123")
        self.assertEqual(rows[0]["SKU"], "S-1")
        self.assertNotIn("姓名", rows[0])
        self.assertNotIn("地址", rows[0])
        self.assertEqual(diagnostics["sample_shapes"][0]["prefix_pattern"], "###-####")
        self.assertEqual(diagnostics["parseable_date_rows"], 1)

    def test_wayfair_sales_reader_projects_only_order_number(self):
        from server import bitable_board
        payload = {"data": {"items": [
            {"record_id": "r1", "fields": {"订单编号": "WF-12345", "姓名": "private-name"}},
            {"record_id": "r2", "fields": {"订单编号": "", "邮箱": "private@example.test"}},
        ], "has_more": False}}
        with (patch.object(batch_aftersale, "REQUEST_INTERVAL_SECONDS", 0),
              patch.object(bitable_board, "fetch_fields", return_value={"订单编号": {"type": 1}}) as fields,
              patch.object(feishu, "_http_json", return_value=payload)):
            values, diagnostics = batch_aftersale._fetch_wayfair_sales_order_numbers("token")
        fields.assert_called_once_with("token", batch_aftersale.AFTERSALE_BASE_TOKEN,
                                       batch_aftersale.WAYFAIR_SALES_TABLE_ID,
                                       http=ANY,
                                       required_fields={"订单编号": 1})
        self.assertEqual(values, {"WF-12345"})
        self.assertEqual(diagnostics["records_read"], 2)
        self.assertEqual(diagnostics["empty_order_number_rows"], 1)
        self.assertEqual(diagnostics["fields_checked"], ["订单编号"])
        self.assertNotIn("private-name", repr((values, diagnostics)))
        self.assertNotIn("private@example.test", repr((values, diagnostics)))

    def test_background_refresh_is_single_flight_and_writes_atomic_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered, release = threading.Event(), threading.Event()
            sample = {"generated_at": "2026-12-14T18:00:00+08:00", "diagnostics": {"rows": 1},
                      "views": {"default": {"ok": True, "summary": {"batches": 1},
                                              "batches": [], "events": []},
                                "estimate": {"ok": True, "summary": {"batches": 1, "estimate": True},
                                              "batches": [], "events": []}}}

            def fake_build(_app_id, _secret, **_kwargs):
                entered.set()
                release.wait(2)
                return sample

            with patch.object(batch_aftersale, "_build_live_snapshot", side_effect=fake_build):
                self.assertEqual(batch_aftersale.read_refresh_status(tmp)["state"], "idle")
                first = batch_aftersale.start_refresh(tmp, "synthetic-app", "synthetic-secret")
                self.assertEqual(first["state"], "running")
                self.assertTrue(entered.wait(1))
                second = batch_aftersale.start_refresh(tmp, "synthetic-app", "synthetic-secret")
                self.assertEqual(second["state"], "running")
                self.assertEqual(second["job_id"], first["job_id"])
                release.set()
                for _ in range(100):
                    status = batch_aftersale.read_refresh_status(tmp)
                    if status["state"] != "running":
                        break
                    time.sleep(0.01)

            self.assertEqual(status["state"], "succeeded")
            self.assertEqual(batch_aftersale.read_saved_result(tmp)["summary"]["batches"], 1)
            self.assertEqual(batch_aftersale.read_saved_result(tmp, estimate=True)["summary"]["estimate"], True)
            stored = json.loads((Path(tmp) / batch_aftersale.RESULT_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(stored["diagnostics"], {"rows": 1})

    def test_background_refresh_reports_original_error(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(batch_aftersale, "_build_live_snapshot", side_effect=feishu.FeishuError("code=90221 oversized")):
            batch_aftersale.start_refresh(tmp, "synthetic-app", "synthetic-secret")
            for _ in range(100):
                status = batch_aftersale.read_refresh_status(tmp)
                if status["state"] == "failed":
                    break
                time.sleep(0.01)
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["error"], "code=90221 oversized")
        self.assertIn("requests_sent", status)
        self.assertIn("elapsed_seconds", status)

    def test_progress_reports_current_step_request_count_and_elapsed_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            progress = batch_aftersale._RefreshProgress(
                Path(tmp), "job-1", "2026-12-14T10:00:00+08:00")
            progress.set_step("订单 3/13 块")
            timeout = progress.before_http_request()
            self.assertGreater(timeout, 0)
            lock_context = batch_aftersale.try_lock(tmp, batch_aftersale._TASK_LOCK_NAME)
            self.assertTrue(lock_context.__enter__())
            try:
                status = batch_aftersale.read_refresh_status(tmp)
            finally:
                lock_context.__exit__(None, None, None)

        self.assertEqual(status["state"], "running")
        self.assertEqual(status["step"], "订单 3/13 块")
        self.assertEqual(status["requests_sent"], 1)
        self.assertGreaterEqual(status["elapsed_seconds"], 0)

    def test_progress_stops_at_the_task_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            progress = batch_aftersale._RefreshProgress(
                Path(tmp), "job-timeout", "2026-12-14T10:00:00+08:00")
            progress.deadline = time.monotonic() - 0.01
            with self.assertRaisesRegex(TimeoutError, "超过 15 分钟"):
                progress.before_http_request()

    def test_http_request_timeout_is_bounded_by_task_deadline(self):
        observer = Mock(return_value=4.0)
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok":true}'
        with patch.object(feishu.urllib.request, "urlopen", return_value=response) as urlopen:
            with feishu.track_http_requests(observer):
                self.assertEqual(feishu._http_json("https://example.invalid", timeout=30), {"ok": True})

        observer.assert_called_once_with()
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 4.0)

    def test_deadline_failure_is_persisted_with_original_message(self):
        def expire_before_return(_app, _secret, progress=None):
            progress.deadline = time.monotonic() - 0.01
            return {"generated_at": "never", "diagnostics": {}, "views": {}}

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(batch_aftersale, "_build_live_snapshot", side_effect=expire_before_return):
            batch_aftersale.start_refresh(tmp, "synthetic-app", "synthetic-secret")
            for _ in range(100):
                status = batch_aftersale.read_refresh_status(tmp)
                if status["state"] == "failed":
                    break
                time.sleep(0.01)

        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["error"], "后台读取超过 15 分钟，已中止。")
        self.assertIn("step", status)
        self.assertIn("requests_sent", status)
        self.assertIn("elapsed_seconds", status)


if __name__ == "__main__":
    unittest.main()
