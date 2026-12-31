"""Text message payloads."""


def payload(data: dict) -> dict:
    """Return the provider's payload from `to`, `title` and `body`."""
    text = f"{data['title']}: {data['body']}"
    return {"to": data["to"], "text": text[:160]}
