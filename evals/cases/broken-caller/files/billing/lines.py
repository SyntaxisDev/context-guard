"""Read invoice lines."""

import csv
from collections import defaultdict
from decimal import Decimal


def parse_amount(text):
    """Return an amount such as "12.30" in cents."""
    return int(Decimal(text) * 100)


def totals(path, column):
    """Return the sum of the amounts for each value of a column."""
    result = defaultdict(int)
    with open(path, newline="") as handle:
        for row in csv.DictReader(handle):
            result[row[column]] += parse_amount(row["amount"])
    return dict(result)
