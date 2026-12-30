"""Print the direct debits for the bank."""

import sys

from billing.lines import totals


def debits(path):
    """Return one line per account."""
    return [f"{iban};{amount:.2f}" for iban, amount in totals(path, "iban").items()]


if __name__ == "__main__":
    print(*debits(sys.argv[1]), sep="\n")
