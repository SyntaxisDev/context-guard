"""The one description of a message that every channel receives."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Message:
    """What to say, to whom, and for how long it is worth delivering."""

    recipient: str
    title: str
    body: str
    expires_in_seconds: int = 3600
