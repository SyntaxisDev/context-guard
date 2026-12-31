"""Email payloads."""

from html import escape

from notify.message import Message


def payload(message: Message) -> dict:
    """Return the provider's payload."""
    return {"to": message.recipient, "subject": message.title, "html": f"<p>{escape(message.body)}</p>"}
