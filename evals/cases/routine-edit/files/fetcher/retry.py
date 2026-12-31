"""Retry with growing pauses."""

import time

MAX_PAUSE = 30


def pauses(attempts):
    """Return the pause before each retry, in seconds."""
    return [min(2**n, MAX_PAUSE) for n in range(attempts - 1)]


def with_retries(action, attempts=4, sleep=time.sleep):
    """Return the action's result; raise its last error when every attempt fails."""
    for pause in pauses(attempts):
        try:
            return action()
        except OSError:
            sleep(pause)
    return action()
