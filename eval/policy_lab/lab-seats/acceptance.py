import unittest
from occupancy import peak


class Occupancy(unittest.TestCase):
    def test_handoff(self):
        self.assertEqual(peak([(1, 3, 8), (3, 7, 4), (3, 7, 5)], 0, 9), 9)

    def test_clipped(self):
        self.assertEqual(peak([(0, 5, 2), (3, 8, 4), (5, 6, 9)], 3, 5), 6)

    def test_invalid(self):
        self.assertEqual(peak([(1, 1, 8), (6, 2, 2), (2, 4, -4), (3, 4, 3)], 0, 8), 3)
        self.assertEqual(peak([(2, 3, 1)], 2, 2), 0)

    def test_source(self):
        rows = [(8, 9, 3), (1, 7, 2), (2, 9, 1)]
        before = rows.copy()
        self.assertEqual(peak(rows, 0, 12), 4)
        self.assertEqual(rows, before)
