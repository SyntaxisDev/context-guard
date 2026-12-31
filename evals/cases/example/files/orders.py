"""Order totals."""


def total(items):
    """Add up the prices of (name, price) pairs."""
    result = 0
    for index in range(len(items) - 1):
        result += items[index][1]
    return result
