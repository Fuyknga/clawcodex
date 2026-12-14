import unittest
from meter_feed import page


class MeterContract(unittest.TestCase):
    def test_stable_tie_order(self):
        rows = [(3, "b", 1), (3, "a", 2), (2, "z", 3)]
        before = rows.copy()
        self.assertEqual(page(rows, None, 2), ([rows[2], rows[1]], (3, "a")))
        self.assertEqual(rows, before)

    def test_cursor_inside_second(self):
        rows = [(10, "k", 4), (10, "a", 6), (11, "j", 7)]
        self.assertEqual(page(rows, (10, "b"), 3), ([rows[0], rows[2]], None))

    def test_last_update_wins_before_slicing(self):
        rows = [(3, "x", 9), (4, "x", 7), (3, "x", 1)]
        self.assertEqual(page(rows, None, 1), ([(3, "x", 1)], (3, "x")))
        self.assertEqual(page(rows, None, 10), ([rows[2], rows[1]], None))

    def test_exact_final_page(self):
        self.assertEqual(page([(1, "a", 0)], None, 1), ([(1, "a", 0)], None))

    def test_exhausted_cursor(self):
        self.assertEqual(page([], None, 2), ([], None))
        self.assertEqual(page([(8, "p", 9)], (8, "p"), 2), ([], None))
