import unittest

from fetcher import client, retry


class ClientTests(unittest.TestCase):
    def test_default_timeout(self):
        self.assertEqual(client.parser().parse_args(["https://example.com"]).timeout, 30)

    def test_pauses_are_capped(self):
        self.assertEqual(retry.pauses(8)[-1], 30)


if __name__ == "__main__":
    unittest.main()
