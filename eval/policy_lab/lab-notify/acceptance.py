import unittest
from subscribers import recipients


class Subscribers(unittest.TestCase):
    def test_disabled(self):
        self.assertEqual(recipients([[1, 2]], {1: False, 2: None}, set()), [2])

    def test_block_priority(self):
        self.assertEqual(recipients([[1, 2, 3]], {3: True, 2: True, 7: True}, [2], False), [3])

    def test_empty(self):
        self.assertEqual(recipients([[], [4]], {4: None}, set(), False), [])

    def test_order(self):
        groups = [[9, 0, 4], [2, 9]]
        self.assertEqual(recipients(groups, {}, set()), [9, 0, 4, 2])
        self.assertEqual(groups, [[9, 0, 4], [2, 9]])
