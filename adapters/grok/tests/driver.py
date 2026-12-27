"""Grok Build installation inspection; the adapter registers no hooks, so there is nothing to fire or decode."""

from pathlib import Path
from typing import ClassVar

from tests.driver_support import Operations, markdown_references


class Driver(Operations):
    """Read the user rules and skills Grok Build loads from its home."""

    runtime = "grok"
    window = 0
    fixtures: ClassVar[dict[str, str]] = {}
    native_file = ".grok/hooks/user.json"

    def instruction_references(self) -> set[Path]:
        """Read the user rules Grok Build loads into every session.

        Returns:
            Absolute Markdown paths those rules reference.
        """
        return markdown_references(sorted((self.home / ".grok/rules").glob("*.md")))
