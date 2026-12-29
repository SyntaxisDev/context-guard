"""Grant or remove BRIEF write access for a Genie plugin: `python access.py install|uninstall`.

BRIEFs live outside the workspace, so the workspace-write sandbox asks before every save. A plugin
user runs this through the packaged launcher to add the BRIEF directory to
`[sandbox_workspace_write].writable_roots` in `$GENIE_HOME/config.toml` (else
`~/.genie/config.toml`), as the script installer does, recorded as this helper's entry of the installation record so
uninstall removes only what it added. Either command also removes the access that the helper of an
earlier version gave to another directory. Install also creates the profile-specific offer marker, so
the SessionStart hook never offers the step again.
"""

import sys
from functools import partial
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from adapters.genie import hooks, mapping  # noqa: E402
from core import access, writable_roots  # noqa: E402

SUMMARY = __doc__.splitlines()[0]

access_spec = partial(writable_roots.helper_spec, mapping.PLUGIN_ACCESS, mapping.RETIRED_ACCESS)
main = partial(access.main, mapping.ACCESS, KIT, SUMMARY, mapping.profile_dir, hooks.load_config, access_spec)

if __name__ == "__main__":
    raise SystemExit(main())
