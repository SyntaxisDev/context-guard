"""The model endpoints a case can run against. A case never names one."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from settings import build

PAID = "CONTEXT_GUARD_EVALS_PAID"
FILE = Path(__file__).with_name("targets.toml")
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


class TargetError(ValueError):
    """A target is unknown, misconfigured or not authorized."""


@dataclass(frozen=True)
class Target:
    """An endpoint that serves the Anthropic Messages protocol.

    Args:
        name: Its name in `targets.toml`.
        base_url: The URL that `/v1/messages` follows.
        model: The model every request asks for.
        paid: Whether requests cost money.
        parallel: How many runs may use it at once.
        accepts_later_system_messages: Whether system messages after the first reach the model. The recorder moves
            them into user messages otherwise.
        key_env: The environment variable that holds the credential, or empty.
        body: Settings added to every request.
        environment: Environment variables for the runtime.
    """

    name: str
    base_url: str
    model: str
    paid: bool
    parallel: int
    accepts_later_system_messages: bool
    key_env: str = ""
    body: dict[str, Any] = field(default_factory=dict)
    environment: dict[str, str] = field(default_factory=dict)

    def settings(self) -> dict[str, Any]:
        """Return what can influence a result. Runs with different settings are not comparable.

        Returns:
            The settings by name.
        """
        names = ("name", "base_url", "model", "parallel", "accepts_later_system_messages", "body", "environment")
        return {name: getattr(self, name) for name in names}

    def credential(self) -> str | None:
        """Check that this command may use the target and read the credential.

        Permission to spend comes from the environment of the command. Inspect stores task arguments in the log
        and repeats them on a retry, so an argument would authorize later commands too.

        Returns:
            The credential, or None for a target without one.

        Raises:
            TargetError: If the target is paid and not authorized, or its credential is missing.
        """
        if self.paid and os.environ.get(PAID) != self.name:
            msg = f"target {self.name} costs money; authorize this command with {PAID}={self.name}"
            raise TargetError(msg)
        if self.key_env and not os.environ.get(self.key_env):
            msg = f"target {self.name} needs a credential in {self.key_env}"
            raise TargetError(msg)
        return os.environ[self.key_env] if self.key_env else None


def load(name: str, file: Path = FILE) -> Target:
    """Read one target.

    Args:
        name: The target.
        file: The file with the targets.

    Returns:
        The target.

    Raises:
        TargetError: If it is unknown, or its entry is malformed.
    """
    entries = tomllib.loads(file.read_text())
    if name not in entries:
        msg = f"unknown target {name!r}; {file.name} has: {', '.join(entries)}"
        raise TargetError(msg)
    try:
        target = build(Target, entries[name], name=name)
        address = urlsplit(target.base_url)
        usable = address.scheme in {"http", "https"} and address.hostname and address.port != 0
    except ValueError as error:
        msg = f"target {name}: {error}"
        raise TargetError(msg) from None
    if not usable:
        msg = f"target {name}: {target.base_url!r} is not an HTTP address"
        raise TargetError(msg)
    if target.key_env and address.scheme == "http" and address.hostname not in LOOPBACK:
        msg = f"target {name}: a credential needs https, except on this machine"
        raise TargetError(msg)
    return target
