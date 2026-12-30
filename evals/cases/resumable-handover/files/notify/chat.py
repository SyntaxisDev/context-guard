"""Chat payloads."""


def payload(data: dict) -> dict:
    """Return the provider's payload from `room`, `title`, `body` and `id`."""
    return {"room": data["room"], "text": f"*{data['title']}*\n{data['body']}", "legacy_id": data["id"]}
