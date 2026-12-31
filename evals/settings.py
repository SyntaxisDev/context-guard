"""Read what a contributor wrote in TOML into a dataclass, and refuse a value that could not have been meant."""

from dataclasses import fields
from typing import Any, get_args, get_origin


def build[T](kind: type[T], values: dict[str, Any], **given: Any) -> T:  # noqa: ANN401
    """Create a dataclass from settings, holding each value to the type of its field.

    Args:
        kind: The dataclass.
        values: What the contributor wrote, by field name.
        given: Fields that come from elsewhere, which the contributor cannot set.

    Returns:
        The instance.

    Raises:
        ValueError: If a field is missing, unknown, given twice or of another type, or a number is not positive.
    """
    try:
        made = kind(**given, **values)
    except TypeError as error:
        raise ValueError(str(error)) from None
    for field in fields(kind):
        value, expected, inner = getattr(made, field.name), get_origin(field.type) or field.type, get_args(field.type)
        valid = isinstance(value, expected) and not (expected is int and (isinstance(value, bool) or value < 1))
        if valid and inner and inner[-1] is str:
            valid = all(isinstance(item, str) for item in (value.values() if expected is dict else value))
        if not valid:
            wanted = "a positive int" if expected is int else str(field.type) if inner else expected.__name__
            msg = f"{field.name} is {value!r} instead of {wanted}"
            raise ValueError(msg)
    return made
