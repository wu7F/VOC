import unittest

from server import wayfair_pairing as p


class WayfairPairingTests(unittest.TestCase):
    def test_total_wins_bitable_fills_gaps_and_ambiguous_keys_are_excluded(self):
        total = [
            [],
            ["型号", "wayfair SKU", "wayfair Part Number", "SKU中文名称", "易仓SKU"],
            [],
            ["", " CONFLICT ", 12345, "总表名", "WH-TOTAL"],
            ["", "AMBIG", "", "歧义名A", "WH-A"],
            ["", "", "AMBIG", "歧义名B", "WH-B"],
        ]
        bitable = [
            {"fields": {"WF Part Number （整个SKU）": "CONFLICT", "易仓SKU": "WH-OLD", "SKU中文名称": "旧表名"}},
            {"fields": {"WF Part Number （整个SKU）": " FILL ", "易仓SKU": "WH-FILL", "SKU中文名称": "补充名"}},
        ]
        records, diagnostics = p.build_pair_records(total, bitable)
        mapping = {r["fields"]["WF Part Number （整个SKU）"]: r["fields"] for r in records}
        self.assertEqual(mapping["CONFLICT"]["易仓SKU"], "WH-TOTAL")
        self.assertEqual(mapping["12345"]["易仓SKU"], "WH-TOTAL")
        self.assertEqual(mapping["FILL"]["易仓SKU"], "WH-FILL")
        self.assertNotIn("AMBIG", mapping)
        self.assertEqual(diagnostics["ambiguous"]["AMBIG"], ["WH-A", "WH-B"])
        self.assertIn({"key": "CONFLICT", "total_sku": "WH-TOTAL", "pairing_sku": "WH-OLD"}, diagnostics["mapping_conflicts"])

    def test_total_sheet_is_read_with_formatted_values(self):
        calls = []
        def fake_http(url, headers):
            calls.append(url)
            if "/wiki/v2/spaces/get_node" in url:
                return {"data": {"node": {"obj_type": "sheet", "obj_token": "sheet-token"}}}
            return {"data": {"valueRange": {"values": [[], [], [], ["", "WF-1", "", "产品", "SKU-1"]]}}}
        values = p.read_total_rows("tenant", "app", "secret", http=fake_http)
        self.assertTrue(any("valueRenderOption=FormattedValue" in url for url in calls))
        self.assertEqual(values[-1][1], "WF-1")

    def test_empty_total_sheet_fails_instead_of_falling_back_to_bitable(self):
        def fake_http(url, headers):
            if "/wiki/v2/spaces/get_node" in url:
                return {"data": {"node": {"obj_type": "sheet", "obj_token": "sheet-token"}}}
            return {"data": {"valueRange": {"values": []}}}
        with self.assertRaisesRegex(ValueError, "没有可解析的 Wayfair SKU 键"):
            p.read_total_rows("tenant", "app", "secret", http=fake_http)


if __name__ == "__main__":
    unittest.main()
