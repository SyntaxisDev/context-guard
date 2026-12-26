"""Install or remove the persistent guidance for a Claude Code plugin: `python instructions.py install|uninstall`.

Run through the packaged launcher. It writes one file,
`rules/context-guard.md` in the Claude configuration directory, and records it as this helper's entry
of the installation record, so uninstall removes only that.
"""

import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from adapters.claude import mapping  # noqa: E402
from core import instructions  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(instructions.main(KIT, mapping.profile_dir, mapping.instructions_entry))
