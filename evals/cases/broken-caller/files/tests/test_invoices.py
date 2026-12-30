import tempfile
import unittest

from billing.invoices import invoices
from billing.lines import parse_amount


class InvoiceTests(unittest.TestCase):
    def test_amounts_are_exact(self):
        self.assertEqual(parse_amount("0.10") + parse_amount("0.20"), parse_amount("0.30"))

    def test_invoice_total(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as handle:
            handle.write("customer,iban,amount\nLinden,NL01,0.10\nLinden,NL01,0.20\n")
            handle.flush()
            self.assertEqual(invoices(handle.name), ["Linden: 0.30 EUR"])


if __name__ == "__main__":
    unittest.main()
