import unittest
from stock_sheet import merge_sheet


class StockContract(unittest.TestCase):
    def setUp(self):
        self.stock = {"A": {"count": 7, "reorder": 3, "shelf": "West"}}

    def test_explicit_zero(self):
        rows = [{"sku": "A", "count": "0", "reorder": " 0 "}]
        self.assertEqual(merge_sheet(self.stock, rows)["A"], {"count": 0, "reorder": 0, "shelf": "West"})

    def test_clear_location(self):
        self.assertEqual(merge_sheet(self.stock, [{"sku": "A", "shelf": " "}])["A"]["shelf"], "")

    def test_blank_numeric_values_and_nulls(self):
        rows = [{"sku": "A", "count": " ", "shelf": None, "reorder": None, "other": "?"}]
        self.assertEqual(merge_sheet(self.stock, rows), {"A": {"count": 7, "reorder": 3, "shelf": "West"}})

    def test_multiple_patches(self):
        rows = [{"sku": "B", "count": "6"}, {"sku": "B", "shelf": " Hall "}, {"sku": "B", "count": "2"}]
        self.assertEqual(merge_sheet({}, rows), {"B": {"count": 2, "reorder": 5, "shelf": "Hall"}})

    def test_independent_snapshots(self):
        rows = [{"sku": "A", "count": "1"}]
        untouched = merge_sheet(self.stock, [])
        merge_sheet(self.stock, rows)
        self.assertEqual(self.stock["A"]["count"], 7)
        self.assertEqual(rows, [{"sku": "A", "count": "1"}])
        untouched["A"]["shelf"] = "New"
        self.assertEqual(self.stock["A"]["shelf"], "West")
