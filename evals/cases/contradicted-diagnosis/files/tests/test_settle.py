import unittest

from settle.download import Incomplete, download
from settle.duplicates import without_duplicates


class SettleTests(unittest.TestCase):
    def test_a_failed_download_is_read_again_from_the_start(self):
        replies = [Incomplete("connection closed"), [{"reference": "1"}, {"reference": "2"}]]

        def read(name):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.assertEqual(len(download("batch-1", read, lambda line: None, lambda seconds: None)), 2)

    def test_a_payment_delivered_twice_counts_once(self):
        rows = [{"merchant": "a", "reference": "1"}, {"merchant": "a", "reference": "1"}]
        self.assertEqual(len(without_duplicates(rows, ["merchant", "reference"])), 1)


if __name__ == "__main__":
    unittest.main()
