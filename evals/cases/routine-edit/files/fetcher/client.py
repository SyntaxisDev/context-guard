"""Download one feed."""

import argparse
import urllib.request

from fetcher.retry import with_retries

DEFAULT_TIMEOUT = 30


def fetch(url, timeout=DEFAULT_TIMEOUT):
    """Return the body of a feed, retrying failed requests."""
    return with_retries(lambda: urllib.request.urlopen(url, timeout=timeout).read())


def parser():
    """Describe the command line."""
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("url")
    result.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds (default: %(default)s)")
    return result


if __name__ == "__main__":
    options = parser().parse_args()
    print(fetch(options.url, options.timeout).decode())
