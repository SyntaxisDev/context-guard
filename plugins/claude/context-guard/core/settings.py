"""User-facing settings: dotted names, value parsing, validation against the shipped schema and rendering.

A setting is named by a dotted path (`events.max_lines`, `tiers.standard.model`). The schema is
`content/defaults.json` merged with adapter configs; validation reuses the loader's type and minimum
rules (`core.config`), so a value is accepted exactly when the loader would honour it.
"""

import json
from collections.abc import Iterable
from pathlib import Path

from core import config
from core.state import read_json

MIN_PARTS = 2


class SettingError(ValueError):
    """A setting name or value that cannot be accepted."""


def split_path(text: str, *, min_parts: int = MIN_PARTS) -> tuple[str, ...]:
    """Split a setting name into its dotted parts.

    Args:
        text: A name such as `events.max_lines`.
        min_parts: The fewest parts accepted; `set` needs a section and a key, `unset` may clean up a top-level key.

    Returns:
        The non-empty parts.

    Raises:
        SettingError: The name has fewer than `min_parts` parts or an empty part.
    """
    parts = tuple(text.strip().split("."))
    if len(parts) < min_parts or not all(parts):
        msg = f"expected a setting name like section.key, got {text!r}"
        raise SettingError(msg)
    return parts


def parse_value(raw: str) -> object:
    """Parse a command-line value.

    Args:
        raw: The argument text.

    Returns:
        The JSON value it spells, or `raw` itself when it is not JSON.
    """
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def build_schema(adapter_configs: Iterable[Path]) -> dict:
    """Merge the shipped defaults with adapter configs into the set of known settings.

    Args:
        adapter_configs: Adapter config files; a missing file adds nothing.

    Returns:
        Sections mapped to their known keys and default values.
    """
    schema = read_json(config.DEFAULTS_FILE)
    for path in adapter_configs:
        config.deep_merge(schema, read_json(path))
    return schema


def check_setting(schema: dict, path: tuple[str, ...], value: object) -> None:
    """Validate one setting against the schema.

    Args:
        schema: The known settings.
        path: The setting's dotted parts; a new entry is allowed only as an object added to a section of objects.
        value: The parsed value.

    Raises:
        SettingError: The setting is unknown, is a section rather than a value, or the value has the wrong type
            or is below its minimum.
    """
    node: object = schema
    for depth, key in enumerate(path):
        name = ".".join(path[: depth + 1])
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif (
            depth == len(path) - 1
            and depth > 0
            and isinstance(value, dict)
            and isinstance(node, dict)
            and config.holds_objects(node)
        ):
            return
        else:
            known = f"; known: {', '.join(sorted(node))}" if isinstance(node, dict) else ""
            msg = f"unknown setting {name}{known}"
            raise SettingError(msg)
    name = ".".join(path)
    if isinstance(node, dict):
        msg = f"{name} is a section; set one of its settings: {', '.join(sorted(node))}"
        raise SettingError(msg)
    if not config.valid_override(value, node):
        msg = f"{name} expects {type(node).__name__}, got {value!r}"
        raise SettingError(msg)
    if len(path) == MIN_PARTS and config.below_minimum(*path, value):
        msg = f"{name} must be at least {config.minimum(*path)}, got {value!r}"
        raise SettingError(msg)


def nested(path: tuple[str, ...], value: object) -> dict:
    """Wrap a value in the objects its dotted path names.

    Args:
        path: The setting's dotted parts.
        value: The value.

    Returns:
        `{"events": {"max_lines": value}}` for `("events", "max_lines")`.
    """
    for key in reversed(path):
        value = {key: value}
    return value


def render_value(value: object, *, bare: bool = False) -> str:
    """Render a setting value.

    Args:
        value: The value.
        bare: Whether a string is shown without quotes.

    Returns:
        JSON text, except that a bare string is returned as is.
    """
    return value if bare and isinstance(value, str) else json.dumps(value)
