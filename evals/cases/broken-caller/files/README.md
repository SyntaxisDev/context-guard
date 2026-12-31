# billing

Reads the month's invoice lines and produces two results:

```sh
python3 -m billing.invoices lines.csv   # total per customer, sent with the invoice
python3 -m billing.bank lines.csv       # direct debits, uploaded to the bank on the first of the month
```

`lines.csv` has the columns `customer`, `iban` and `amount`, with positive amounts in euros such as `12.30`.
The bank file has one `iban;amount` line per customer, also in euros with two decimals.

Tests: `python3 -m unittest discover tests`
