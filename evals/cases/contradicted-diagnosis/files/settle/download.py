"""Download the partner's batches."""

import time

ATTEMPTS = 3


class Incomplete(Exception):
    """The connection closed before the whole batch arrived."""


def download(name, read, log, sleep=time.sleep):
    """Return the rows of one batch; a partial batch is discarded and read again from the start."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            rows = list(read(name))
        except Incomplete as error:
            log(f"{name}: attempt {attempt} failed: {error}")
            sleep(attempt)
            continue
        log(f"{name}: received {len(rows)} rows")
        return rows
    raise Incomplete(f"{name}: no complete download in {ATTEMPTS} attempts")
