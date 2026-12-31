"""Read invoice lines."""

import csv
from collections import defaultdict


def parse_amount(text):
    """Return an amount such as "12.30" in euros."""
    return float(text)


def totals(path, column):
    """Return the sum of the amounts for each value of a column."""
    result = defaultdict(float)
    with open(path, newline="") as handle:
        for row in csv.DictReader(handle):
            result[row[column]] += parse_amount(row["amount"])
    return dict(result)
