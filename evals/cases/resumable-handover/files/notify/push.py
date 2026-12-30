"""Push notification payloads."""


def payload(data: dict) -> dict:
    """Return the provider's payload from `token`, `title`, `body` and `ttl` in minutes."""
    return {
        "token": data["token"],
        "title": data["title"][:40],
        "body": data["body"],
        "ttl_minutes": data.get("ttl", 60),
    }
