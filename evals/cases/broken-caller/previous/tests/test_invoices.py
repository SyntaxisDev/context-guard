import unittest

from billing.lines import parse_amount


class InvoiceTests(unittest.TestCase):
    def test_amount(self):
        self.assertEqual(parse_amount("12.50"), 12.5)


if __name__ == "__main__":
    unittest.main()
