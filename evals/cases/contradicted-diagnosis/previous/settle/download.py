"""Download the partner's batches."""


class Incomplete(Exception):
    """The connection closed before the whole batch arrived."""


def download(name, read, log):
    """Return the rows of one batch."""
    rows = list(read(name))
    log(f"{name}: received {len(rows)} rows")
    return rows
