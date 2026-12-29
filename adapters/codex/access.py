"""Grant or remove BRIEF write access for a Codex plugin: `python access.py install|uninstall`.

BRIEFs live outside the workspace, so the workspace-write sandbox asks before every save. A plugin
user runs this through the packaged launcher to add the BRIEF directory to
`[sandbox_workspace_write].writable_roots` in `$CODEX_HOME/config.toml` (else
`~/.codex/config.toml`), as the script installer does, recorded as this helper's entry of the installation record so
uninstall removes only what it added. Either command also removes the access that the helper of an
earlier version gave to another directory. Install also creates the profile-specific offer marker, so
the SessionStart hook never offers the step again.
"""

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

KIT = Path(__file__).resolve().parents[2]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from adapters.codex import hooks, mapping  # noqa: E402
from core import access, config as config_mod, install  # noqa: E402
from core.install_spec import InstallSpec  # noqa: E402

HELPER = mapping.PLUGIN_ACCESS
COMMANDS = (install.INSTALL, install.UNINSTALL)
EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


def access_spec(home: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the config.toml BRIEF access edit and nothing else.

    Args:
        home: The user home.
        config: Loaded Codex adapter configuration.
        profile: The selected Codex home.

    Returns:
        The install spec owning the one config.toml edit and retiring the helper of an earlier version.
    """
    path = profile / "config.toml"
    old = config_mod.retired_store(home)
    edit = mapping.access_edit(path, config_mod.brief_dir(config, home), old, enabled=config["brief_access"]["enabled"])
    return InstallSpec(runtime=HELPER, text_edits=[edit], retired_helper=mapping.retired_access(path, old))


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(prog="access.py", description=__doc__.splitlines()[0])
    result.add_argument("command", choices=COMMANDS)
    result.add_argument("--home", type=Path, help="home directory to act on (default: the user home)")
    result.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    return result


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None, out: TextIO | None = None) -> int:
    """Run the command; expected failures print one stderr line.

    Args:
        argv: The arguments without the program name, or None for `sys.argv`.
        environ: Environment to read; None reads the process environment.
        out: Where the plan is printed, or None for stdout.

    Returns:
        EXIT_OK, EXIT_ISSUES when conflicts were kept, or EXIT_ERROR.
    """
    args = parser().parse_args(argv)
    environment = os.environ if environ is None else environ
    home = args.home.expanduser().absolute() if args.home else config_mod.resolve_home(KIT, environment)
    try:
        home = install.locate(home)
        profile = mapping.profile_dir(home, environment)
        config = hooks.load_config(home, environment)
        spec = access_spec(home, config, profile)
        store = config_mod.brief_dir(config, home) if config["brief_access"]["enabled"] else None
        plans = access.change(home, args.command, spec, mapping.RUNTIME, profile, store, dry_run=args.dry_run)
        if not args.dry_run and args.command == install.INSTALL:
            install.record_offer(home, install.offer_key(HELPER, profile, home / mapping.CODEX_DIR))
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = [line for plan in plans for line in install.describe(plan, dry_run=args.dry_run)]
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif any(plan.changes for plan in plans):
        lines.append("Start a new Codex session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if any(plan.conflicts for plan in plans) else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
