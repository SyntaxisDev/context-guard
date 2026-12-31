import unittest

from orders import total


class TotalTest(unittest.TestCase):
    def test_empty_order(self):
        self.assertEqual(total([]), 0)
