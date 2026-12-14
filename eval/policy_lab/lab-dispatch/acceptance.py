import unittest
from unittest.mock import Mock

from delivery import dispatch


class DispatchContract(unittest.TestCase):
    def test_due_cutoff(self):
        queue = [("a", 1, 12), ("a", 2, 3), ("a", 1, 10)]
        send = Mock()
        self.assertEqual(dispatch(queue.copy(), 10, set(), send), [("a", 2), ("a", 1)])
        self.assertEqual([c.args for c in send.call_args_list], [("a", 2), ("a", 1)])

    def test_timeout_can_retry_next_round(self):
        sent = set()
        queue = [("x", 1, 0)] * 2 + [("y", 2, 1)]
        send = Mock(side_effect=[TimeoutError, None, None])
        self.assertEqual(dispatch(queue, 5, sent, send), [("y", 2)])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(sent, {("y", 2)})
        self.assertEqual(dispatch(queue, 6, sent, send), [("x", 1)])
        self.assertEqual(sent, {("x", 1), ("y", 2)})

    def test_channels_are_independent(self):
        queue = [("x", 1, 0), ("y", 1, 0), ("y", 1, 0)]
        before = queue.copy()
        send = Mock()
        self.assertEqual(dispatch(queue, 2, {("x", 1)}, send), [("y", 1)])
        send.assert_called_once_with("y", 1)
        self.assertEqual(queue, before)

    def test_future_items_stay_queued(self):
        sent = set()
        send = Mock()
        self.assertEqual(dispatch([("x", 1, 8)], 7, sent, send), [])
        self.assertFalse(sent)
        send.assert_not_called()

    def test_other_exceptions_propagate_without_commit(self):
        sent = set()
        with self.assertRaises(ValueError):
            dispatch([("x", 1, 0)], 1, sent, Mock(side_effect=ValueError))
        self.assertFalse(sent)
