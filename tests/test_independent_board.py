"""Independent-site read-only aggregation contract tests."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import unittest

from server import independent_board


UTC8 = timezone(timedelta(hours=8))


def ms(year, month, day, hour=0, minute=0, second=0):
    return int(datetime(year, month, day, hour, minute, second, tzinfo=UTC8).timestamp() * 1000)


SALES = [
    {"fields": {"SKU": "S1", "订单时间": ms(2026, 10, 31, 23, 59, 59)}},
    {"fields": {"SKU": "S1", "订单时间": ms(2026, 11, 1)}},
    {"fields": {"SKU": "S1", "订单时间": ms(2026, 11, 1, 0, 0, 1)}},
    {"fields": {"SKU": "S2", "订单时间": ms(2026, 12, 1)}},
    {"fields": {"SKU": "S3", "订单时间": None}},
    {"fields": {"SKU": "", "订单时间": ms(2026, 11, 1)}},
]

RETURNS = [
    {"fields": {"SKU": "S1", "订单时间": ms(2026, 11, 1), "内容要点-文本格式": "缺件,破损；包装", "问题详细描述": "Outer carton crushed."}},
    {"fields": {"SKU": "S1", "订单时间": ms(2026, 11, 1), "内容要点-文本格式": "", "问题详细描述": "Outer carton crushed."}},
    {"fields": {"SKU": "S2", "订单时间": ms(2026, 12, 1), "内容要点-文本格式": "功能故障", "问题详细描述": ""}},
]


class IndependentBoardTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, tzinfo=UTC8)

    def test_source_table_ids(self):
        self.assertEqual(independent_board.SALES_TABLE, "tblU582ZjhDZvzO4")
        self.assertEqual(independent_board.AFTERSALE_TABLE, "tblST8zuOCkTaSnD")

    def test_detail_field_is_not_required_or_reported(self):
        def read(_token, table_id, required, _http):
            if table_id == independent_board.AFTERSALE_TABLE:
                self.assertEqual(required, {"SKU": 1, "订单时间": 5,
                                            independent_board.REASON_FIELD: 1})
                return [{"fields": {"SKU": "S1", "订单时间": ms(2026, 11, 1),
                                    independent_board.REASON_FIELD: "破损"}}], 1
            self.assertEqual(required, {"SKU": 1, "订单号": 1, "订单时间": 5})
            return SALES, 1
        with patch.object(independent_board, "_read", side_effect=read):
            result = independent_board._build("token", "id", "secret", self.now)
        self.assertTrue(result["ok"])
        self.assertFalse(any("问题详细描述" in item["message"] for item in result["diagnostics"]))
        self.assertEqual(result["independent"]["reasons"]["field_name"], independent_board.REASON_FIELD)

    def _read(self, _token, table_id, _required, _http):
        if table_id == independent_board.SALES_TABLE:
            return SALES, 1
        if table_id == independent_board.AFTERSALE_TABLE:
            return RETURNS, 1
        raise AssertionError(table_id)

    def test_contract_counts_boundary_diagnostics_and_reasons(self):
        with patch.object(independent_board, "_read", side_effect=self._read):
            result = independent_board._build("token", "id", "secret", self.now)

        self.assertTrue(result["ok"])
        self.assertEqual(result["months"], ["2026-10", "2026-11", "2026-12"])
        total = result["independent"]["total"]
        self.assertEqual((total["2026-10"]["numerator"], total["2026-10"]["denominator"]), (0, 1))
        self.assertEqual((total["2026-11"]["numerator"], total["2026-11"]["denominator"]), (2, 2))
        self.assertEqual((total["2026-12"]["numerator"], total["2026-12"]["denominator"]), (1, 1))
        diag = {item["code"]: item["message"] for item in result["diagnostics"]}
        self.assertIn("sales_invalid_rows", diag)
        self.assertIn("sales_missing_date", diag)
        self.assertIn("sales_missing_sku", diag)
        self.assertEqual(sum(item["count"] for item in result["independent"]["reasons"]["field_items"]), 15)
        labels = {item["category"] for item in result["independent"]["reasons"]["field_items"]}
        self.assertEqual(labels, {"缺件", "破损", "包装", "未注明", "功能故障"})
        self.assertNotIn("detail_items", result["independent"]["reasons"])
        self.assertEqual(result["independent"]["reasons"]["field_name"], "内容要点-文本格式")
        self.assertIn("功能故障", {item["category"] for item in result["independent"]["reasons"]["field_items"]})

    def test_no_sales_month_is_unknown(self):
        sales = [{"fields": {"SKU": "S1", "订单时间": ms(2026, 11, 1)}}]
        returns = [{"fields": {"SKU": "S1", "订单时间": ms(2026, 12, 1), "内容要点-文本格式": "原因"}}]
        with patch.object(independent_board, "_read", side_effect=lambda _t, table_id, _r, _h: (sales if table_id == independent_board.SALES_TABLE else returns, 1)):
            result = independent_board._build("token", "id", "secret", self.now)
        row = next(item for item in result["independent"]["sku_month"] if item["month"] == "2026-12")
        self.assertIsNone(row["numerator"])
        self.assertIsNone(row["denominator"])
        self.assertIsNone(row["rate"])

    def test_refresh_failure_returns_stale_previous_snapshot(self):
        cache = {}
        good = {"ok": True, "platform": "Independent", "fetched_at": "old", "last_success_at": "old"}
        cache[("id", "secret", independent_board.APP_TOKEN)] = {"snapshot": good, "expires": 0}
        with patch.object(independent_board.feishu, "get_tenant_token", side_effect=RuntimeError("network")):
            result = independent_board.get_board("id", "secret", refresh=True, now_fn=lambda: self.now, cache=cache)
        self.assertTrue(result["stale"])
        self.assertEqual(result["fetched_at"], "old")
        self.assertIn("加载失败", result["error"])

    def test_explicit_multiplier_uses_sku_marker_and_amount_anomalies_count_one(self):
        sales = [
            {"fields": {"SKU": "S1*2", "订单金额": "499*2", "订单时间": ms(2026, 11, 1)}},
            {"fields": {"SKU": "S1", "订单金额": 0, "订单时间": ms(2026, 11, 2)}},
            {"fields": {"SKU": "S1", "订单金额": "bad", "订单时间": ms(2026, 11, 3)}},
        ]
        returns = []
        with patch.object(independent_board, "_read", side_effect=lambda _t, table_id, _r, _h: (sales if table_id == independent_board.SALES_TABLE else returns, 1)):
            result = independent_board._build("token", "id", "secret", self.now)
        total = result["independent"]["total"]["2026-11"]
        self.assertEqual(total["denominator"], 4)
        row = next(item for item in result["independent"]["sku_month"] if item["sku"] == "S1")
        self.assertEqual(row["denominator"], 4)
        codes = {item["code"] for item in result["diagnostics"]}
        self.assertIn("amount_zero", codes)
        self.assertIn("amount_invalid", codes)

    def test_only_consecutive_same_order_and_full_sku_rows_collapse(self):
        sales = [
            {"fields": {"订单号": "1264", "SKU": "白色电动", "订单金额": 499,
                        "订单时间": ms(2026, 12, 1)}},
            {"fields": {"订单号": "1264", "SKU": "白色电动", "订单金额": 499,
                        "订单时间": ms(2026, 12, 1)}},
            # Same order, distinct full SKU: this remains a separate unit.
            {"fields": {"订单号": "1264", "SKU": "米白色电动", "订单金额": 499,
                        "订单时间": ms(2026, 12, 1)}},
            # The first SKU reappears after another SKU, so it is nonconsecutive
            # and must remain counted, with a diagnostic only.
            {"fields": {"订单号": "1264", "SKU": "白色电动", "订单金额": 499,
                        "订单时间": ms(2026, 12, 1)}},
        ]
        returns = [{"fields": {"SKU": "白色电动", "订单时间": ms(2026, 12, 1),
                               independent_board.REASON_FIELD: "破损"}}]
        with patch.object(independent_board, "_read",
                          side_effect=lambda _t, table_id, _r, _h:
                          (sales if table_id == independent_board.SALES_TABLE else returns, 1)):
            result = independent_board._build("token", "id", "secret", self.now)
        total = result["independent"]["total"]["2026-12"]
        self.assertEqual(total["denominator"], 3)
        self.assertEqual((total["numerator"], total["rate"]), (1, 33.3333))
        sku_rows = {row["sku"]: row for row in result["independent"]["sku_month"]}
        self.assertEqual(sku_rows["白色电动"]["denominator"], 2)
        self.assertEqual(sku_rows["米白色电动"]["denominator"], 1)
        diag = next(item for item in result["diagnostics"]
                    if item["code"] == "nonconsecutive_duplicate_orders")
        self.assertEqual(diag["count"], 1)
        self.assertIn("订单 1264 / SKU 白色电动", diag["message"])


if __name__ == "__main__":
    unittest.main()
