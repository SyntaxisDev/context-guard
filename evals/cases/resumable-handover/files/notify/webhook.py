"""Webhook payloads."""

import json


def payload(data: dict) -> dict:
    """Return the request from `url`, `title` and `body`."""
    return {"url": data["url"], "content": json.dumps({"title": data["title"], "body": data["body"]})}
