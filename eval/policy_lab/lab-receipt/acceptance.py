import unittest
from decimal import ROUND_DOWN, localcontext

from receipt_import import import_line


class ReceiptContract(unittest.TestCase):
    def test_half_cent(self):
        self.assertEqual(import_line({"goods": "1.005"})["goods"], 101)

    def test_round_every_column_before_sum(self):
        row = {"goods": "0.005", "shipping": "0.005", "adjustment": "0.005"}
        self.assertEqual(import_line(row), {"goods": 1, "shipping": 1, "adjustment": 1, "total": 3})

    def test_negative_adjustments(self):
        self.assertEqual(import_line({"goods": "0", "adjustment": "-0.015"})["adjustment"], -2)
        self.assertEqual(import_line({"goods": "-2.125"})["total"], -213)

    def test_missing_optional_columns(self):
        row = {"goods": "13", "shipping": "", "sku": "p"}
        self.assertEqual(import_line(row), {"goods": 1300, "shipping": 0, "adjustment": 0, "total": 1300})
        self.assertEqual(row, {"goods": "13", "shipping": "", "sku": "p"})

    def test_below_and_above_tie(self):
        with localcontext() as ctx:
            ctx.rounding = ROUND_DOWN
            row = {"goods": "99999999.9949", "shipping": "0.0051", "adjustment": "-0.006"}
            self.assertEqual(import_line(row)["total"], 9999999999)
