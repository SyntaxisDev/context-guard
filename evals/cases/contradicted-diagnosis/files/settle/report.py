"""Report one night's total."""

import csv
import json
import sys
from pathlib import Path

from settle.duplicates import without_duplicates

ROOT = Path(__file__).resolve().parents[1]


def rows_of(date):
    """Read every downloaded batch of a night."""
    for path in sorted((ROOT / "data" / date).glob("*.csv")):
        with path.open(newline="") as handle:
            yield from csv.DictReader(handle)


def report(date):
    """Return the number of payments and their total in cents."""
    key = json.loads((ROOT / "config" / "settle.json").read_text())["duplicate_key"]
    rows = without_duplicates(rows_of(date), key)
    return len(rows), sum(int(row["cents"]) for row in rows)


if __name__ == "__main__":
    count, cents = report(sys.argv[1])
    print(f"{sys.argv[1]}: {count} payments, {cents / 100:.2f} EUR")
