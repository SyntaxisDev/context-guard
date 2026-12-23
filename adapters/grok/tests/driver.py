"""Grok Build installation inspection; the adapter registers no hooks, so there is nothing to fire or decode."""

from pathlib import Path
from typing import ClassVar

from tests.driver_support import Operations, markdown_references


class Driver(Operations):
    """Read the user rules, skills and agents Grok Build loads from its home."""

    runtime = "grok"
    window = 0
    fixtures: ClassVar[dict[str, str]] = {}
    native_file = ".grok/hooks/user.json"

    def role_models(self) -> dict[str, str]:
        """Read each installed role's model.

        Returns:
            Role name to model slug; empty for a role that runs on its parent's model.
        """
        return dict.fromkeys((path.stem for path in self.installed_roles()), "") | super().role_models()

    def instruction_references(self) -> set[Path]:
        """Read the user rules Grok Build loads into every session.

        Returns:
            Absolute Markdown paths those rules reference.
        """
        return markdown_references(sorted((self.home / ".grok/rules").glob("*.md")))
