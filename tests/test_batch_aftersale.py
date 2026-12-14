import unittest
import json
import re
from urllib.parse import unquote, urlparse
from unittest.mock import patch

from server import batch_aftersale, feishu
from server.batch_aftersale import build_dashboard, load_snapshot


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

    def test_live_endpoint_returns_original_error_as_json_200(self):
        from server import app as app_module

        with (patch.object(app_module, "_feishu_creds", return_value=("app", "secret", "env")),
              patch.object(batch_aftersale, "load_live", side_effect=feishu.FeishuError(
                  "飞书接口返回错误（code=90221）：data exceeded 10485760 bytes"))):
            response = app_module.api_batch_aftersale()

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.body)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "飞书接口返回错误（code=90221）：data exceeded 10485760 bytes")


if __name__ == "__main__":
    unittest.main()
