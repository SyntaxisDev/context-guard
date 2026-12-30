"""Print the total of each customer's invoice."""

import sys

from billing.lines import totals


def invoices(path):
    """Return one line per customer."""
    return [f"{customer}: {total} EUR" for customer, total in totals(path, "customer").items()]


if __name__ == "__main__":
    print(*invoices(sys.argv[1]), sep="\n")
