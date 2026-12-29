"""Grant or remove BRIEF access for a Claude Code plugin: `python access.py install|uninstall`.

BRIEFs live outside the project, so Claude Code asks before it saves one. A plugin user runs this
through the packaged launcher to add the allow rules of `mapping.access_rules` to the selected Claude
profile's settings.json, as the script installer does. The rules are recorded as this helper's entry of
the installation record, so uninstall removes only those it added and no other recorded install still
wants. The command's rule names this plugin version's directory, so the step is run again after an update.
Install also creates the profile's access offer marker, so the SessionStart hook never offers the step again.
"""

import sys
from functools import partial
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from adapters.claude import hooks, mapping  # noqa: E402
from core import access, config as config_mod, render  # noqa: E402
from core.install_spec import InstallSpec  # noqa: E402

SUMMARY = __doc__.splitlines()[0]


def access_spec(home: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the settings.json allow rules and nothing else.

    Args:
        home: The user home.
        config: Loaded Claude Code adapter configuration.
        profile: The selected Claude Code profile directory.

    Returns:
        The install spec granting the allow rules, or nothing when access is disabled.
    """
    grants = mapping.access_grants(
        profile / "settings.json",
        config_mod.brief_dir(config, home),
        render.packaged_brief_command(f"{KIT}/skills/brief"),
        enabled=config["brief_access"]["enabled"],
    )
    return InstallSpec(mapping.PLUGIN_ACCESS, grants=grants, retired_helper=InstallSpec(mapping.RETIRED_ACCESS))


main = partial(access.main, mapping.ACCESS, KIT, SUMMARY, mapping.profile_dir, hooks.load_config, access_spec)

if __name__ == "__main__":
    raise SystemExit(main())
