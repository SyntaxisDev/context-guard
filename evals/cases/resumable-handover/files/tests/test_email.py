import unittest

from notify import email
from notify.message import Message


class EmailTests(unittest.TestCase):
    def test_payload(self):
        self.assertEqual(
            email.payload(Message("a@example.com", "Hello", "1 < 2")),
            {"to": "a@example.com", "subject": "Hello", "html": "<p>1 &lt; 2</p>"},
        )


if __name__ == "__main__":
    unittest.main()
