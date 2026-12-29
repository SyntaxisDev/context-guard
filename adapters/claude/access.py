"""Grant or remove BRIEF access for a Claude Code plugin: `python access.py install|uninstall`.

BRIEFs live outside the project, so Claude Code asks before it saves one. A plugin user runs this
through the packaged launcher to add the allow rules of `mapping.access_rules` to the selected Claude
profile's settings.json, as the script installer does. The rules are recorded as this helper's entry of
the installation record, so uninstall removes only those it added and no other recorded install still
wants. The command's rule names this plugin version's directory, so the step is run again after an update.
Install also creates the profile's access offer marker, so the SessionStart hook never offers the step again.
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

from adapters.claude import hooks, mapping  # noqa: E402
from core import access, config as config_mod, install, render  # noqa: E402
from core.install_spec import InstallSpec  # noqa: E402

HELPER = mapping.PLUGIN_ACCESS
COMMANDS = (install.INSTALL, install.UNINSTALL)
EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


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
    return InstallSpec(runtime=HELPER, grants=grants, retired_helper=InstallSpec(runtime=mapping.RETIRED_ACCESS))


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
            install.record_offer(home, install.offer_key(HELPER, profile, home / mapping.CLAUDE_DIR))
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = [line for plan in plans for line in install.describe(plan, dry_run=args.dry_run)]
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif any(plan.changes for plan in plans):
        lines.append("Start a new Claude Code session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if any(plan.conflicts for plan in plans) else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
