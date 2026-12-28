import unittest
from datetime import datetime

from server import walmart_board as w


class WalmartBoardTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 23, 12, 0, tzinfo=w.UTC8)
        self.sales = [
            {"平台": "Walmart", "店铺账号": "korner", "仓库SKU": " SKU-A ", "销量": 10,
             "月份（自然月）": 1796083200000},
            {"平台": "Walmart", "店铺账号": "korner", "仓库SKU": "SKU-A", "销量": 20,
             "月份（自然月）": 1793491200000},
            {"平台": "Walmart", "店铺账号": "Southwest", "仓库SKU": "SKU-B", "销量": 8,
             "月份（自然月）": 1793491200000},
            {"平台": "Walmart", "店铺账号": "Tianyichen", "仓库SKU": "SKU-C", "销量": 6,
             "月份（自然月）": 1793491200000},
        ]

    def test_live_bitable_record_fields_are_flattened(self):
        rows = w._sales_rows([
            {"record_id": "rec1", "fields": {"平台": "Walmart", "仓库SKU": "SKU-A"}},
            {"record_id": "rec2", "fields": {"平台": "Amazon"}},
            {"record_id": "rec3"},
        ])
        self.assertEqual(rows[0]["平台"], "Walmart")
        self.assertEqual(rows[1]["平台"], "Amazon")
        self.assertEqual(rows[2], {})

    def test_iso_and_excel_serial_months_are_taipei_months(self):
        self.assertEqual(w._month_from_after("2026-11-30T22:53:44Z"), "2026-12")
        self.assertEqual(w._month_from_after("2026/7/9"), "2026-07")
        self.assertEqual(w._month_from_after(46350), "2026-11")
        self.assertIsNone(w._month_from_after(""))

    def test_pairing_name_is_presentation_only(self):
        plain = w.build_snapshot(self.sales, {}, self.now)
        named = w.build_snapshot(self.sales, {}, self.now,
            pair_map={"SKU-A": {"sku": "SKU-A", "display_name": "配对名称"}})
        plain_row = next(r for r in plain["walmart"]["sku_month"] if r["sku"] == "SKU-A")
        named_row = next(r for r in named["walmart"]["sku_month"] if r["sku"] == "SKU-A")
        self.assertEqual(named_row["display_name"], "配对名称")
        self.assertEqual({k: v for k, v in named_row.items() if k != "display_name"},
                         {k: v for k, v in plain_row.items() if k != "display_name"})

    def test_sheet_reader_requests_formatted_computed_values(self):
        seen = []
        def fake_http(url, headers):
            seen.append(url)
            return {"data": {"valueRange": {"values": [["J 列计算结果"]]}}}
        values = w._sheet_values_calculated("token", "spreadsheet", "sheet", http=fake_http)
        self.assertIn("valueRenderOption=FormattedValue", seen[0])
        self.assertEqual(values[0][0], "J 列计算结果")

    def test_formula_text_is_not_a_reason_and_is_diagnosed(self):
        out = w.build_snapshot(self.sales, {"26.11": {
            "header": ["店铺", "退货退款日期", "退货退款商品SKU", "内容要点-文本格式"],
            "walmart_rows": [{
                "店铺": "Walmart Korner", "退货退款日期": "2026/11/18",
                "退货退款商品SKU": "SKU-A", "内容要点-文本格式": 'IF(I14="","",I14)', "_row": 14,
            }],
        }}, self.now)
        self.assertEqual(out["walmart"]["reasons"][0]["reason"], "未注明")
        diagnostic = {x["code"]: x["count"] for x in out["diagnostics"]}
        self.assertEqual(diagnostic["reason_formula_text"], 1)
        self.assertIn("公式文本", out["walmart"]["diagnostic_rows"][0]["reason"])

    def test_mapping_exact_sku_carry_forward_t01_unknown_and_missing_reason(self):
        tabs = {
            "26.11": {"header": ["店铺", "退货退款日期", "退货退款商品SKU", "归因", "内容要点-文本格式"], "walmart_rows": [
                {"店铺": "Walmart Korner", "退货退款日期": "2026-11-18T12:00:00Z", "退货退款商品SKU": "SKU-A\n", "归因": "I 列值", "内容要点-文本格式": "J 计算值", "_row": 8},
                {"店铺": "Walmart Korner", "退货退款日期": "2026-11-18T12:00:00Z", "退货退款商品SKU": "SKU-A", "归因": "I 列值", "内容要点-文本格式": "J 计算值", "_row": 8},
                {"店铺": "Walmart Korner", "退货退款日期": "2026-11-18T12:00:00Z", "退货退款商品SKU": "SKU A", "归因": "I 列值", "内容要点-文本格式": "J 计算值", "_row": 9},
                {"店铺": "Walmart 喜宸", "退货退款日期": 46350, "退货退款商品SKU": "SKU-A", "归因": "I 列值", "内容要点-文本格式": "喜宸原因", "_row": 9},
                {"店铺": "Walmart Southwest", "退货退款日期": 46350, "退货退款商品SKU": "SKU-T01-A", "_row": 10},
                {"店铺": "Walmart New Shop", "退货退款日期": 46350, "退货退款商品SKU": "SKU-A", "_row": 11},
                {"店铺": "Temu Shop", "退货退款日期": 46350, "退货退款商品SKU": "SKU-A", "_row": 12},
            ]},
            # The real 26.12 sheet has no 归因 column; valid rows must say 未注明.
            "26.12": {"header": ["店铺", "退货退款日期", "退货退款商品SKU"], "walmart_rows": [
                {"店铺": "Walmart Southwest", "退货退款日期": "2026-12-10T00:00:00Z", "退货退款商品SKU": "SKU-B", "归因": "I 列值不能回落", "_row": 5},
                {"店铺": "Walmart Korner", "退货退款日期": "2026-12-11T00:00:00Z", "退货退款商品SKU": "  ", "归因": "", "_row": 6},
                {"店铺": "Walmart Korner", "退货退款日期": "", "退货退款商品SKU": "", "_row": 7},
            ]},
        }
        out = w.build_snapshot(self.sales, tabs, self.now)
        shops = {x["account"]: x for x in out["walmart"]["shops"]}
        # Duplicate source keys still count as separate after-sale rows.
        self.assertEqual(shops["korner"]["months"]["2026-11"]["numerator"], 2)
        self.assertEqual(shops["korner"]["months"]["2026-12"]["numerator"], 0)
        self.assertEqual(shops["Southwest"]["months"]["2026-11"]["rate"], 12.5)
        self.assertEqual(shops["Tianyichen"]["months"]["2026-11"]["rate"], 0)
        self.assertEqual(shops["Southwest"]["months"]["2026-12"]["numerator"], 0)
        reasons = out["walmart"]["reasons"]
        self.assertEqual(sum(x["count"] for x in reasons if x["store"] == "korner"), 2)
        self.assertEqual({x["reason"] for x in reasons if x["store"] == "korner"}, {"J 计算值"})
        self.assertIn("未注明", {x["reason"] for x in reasons})
        self.assertNotIn("I 列值不能回落", {x["reason"] for x in reasons})
        counts = {x["code"]: x["count"] for x in out["diagnostics"]}
        self.assertEqual(counts["return_carried_forward"], 1)
        self.assertEqual(counts["unknown_after_store"], 1)
        self.assertEqual(counts["t01_excluded"], 1)
        self.assertEqual(counts["return_missing_sku"], 1)
        self.assertEqual(counts["return_no_sales_month"], 2)
        self.assertNotIn("SKU-T01-A", {x["sku"] for x in out["walmart"]["sku_month"]})

    def test_unmatched_old_and_unknown_dates_are_diagnostic_not_rates(self):
        tabs = {"26.10": {"header": ["店铺", "退货退款日期", "退货退款商品SKU"], "walmart_rows": [
            {"店铺": "Walmart Korner", "退货退款日期": 46320, "退货退款商品SKU": "NO-SALES", "_row": 21},
            {"店铺": "Walmart Korner", "退货退款日期": "not a date", "退货退款商品SKU": "SKU-A", "_row": 22},
        ]}}
        out = w.build_snapshot(self.sales, tabs, self.now)
        counts = {x["code"]: x["count"] for x in out["diagnostics"]}
        self.assertEqual(counts["return_no_sales_month"], 1)
        self.assertEqual(counts["return_invalid_date"], 1)
        self.assertEqual(out["walmart"]["totals"]["2026-11"]["numerator"], 0)


if __name__ == "__main__":
    unittest.main()
