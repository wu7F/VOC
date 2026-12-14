import unittest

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


if __name__ == "__main__":
    unittest.main()
