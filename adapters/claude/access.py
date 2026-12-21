"""Grant or remove handoff write access for a Claude Code plugin: `python access.py install|uninstall`.

Handoffs live outside the project, so Claude Code asks before every handoff write. A plugin user
runs this through the packaged launcher to add the `Edit(//<handoff dir>/**)` allow rule to
the selected Claude profile settings.json, as the script installer does. The rule is recorded as this
helper's entry of the installation record, so uninstall removes it only when the helper added it and no
other recorded install still wants it. Install also creates the
profile-specific handoff access offer marker, so the SessionStart hook never
offers the step again.
"""

import argparse
import os
import sys
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import TextIO

KIT = Path(__file__).resolve().parents[2]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from adapters.claude import hooks, mapping  # noqa: E402
from core import config as config_mod, install  # noqa: E402
from core.install_spec import InstallSpec  # noqa: E402

HELPER = mapping.PLUGIN_ACCESS
COMMANDS = (install.INSTALL, install.UNINSTALL)
EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


def access_spec(home: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the settings.json allow rule and nothing else.

    Args:
        home: The user home.
        config: Loaded Claude Code adapter configuration.
        profile: The selected Claude Code profile directory.

    Returns:
        The install spec granting the one allow rule, or nothing when access is disabled.
    """
    grants = mapping.access_grants(
        profile / "settings.json", config_mod.handoff_dir(config, home), enabled=config["handoff_access"]["enabled"]
    )
    return InstallSpec(runtime=HELPER, grants=grants)


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(prog="access.py", description=__doc__.splitlines()[0])
    result.add_argument("command", choices=COMMANDS)
    result.add_argument("--home", type=Path, help="home directory to act on (default: the user home)")
    result.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    result.add_argument("--force", action="store_true", help="passed to the installer, keeping backups")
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
        profile = mapping.profile_dir(home, environment)
        spec = access_spec(home, hooks.load_config(home, environment), profile)
        key = install.helper_key(HELPER, mapping.RUNTIME, profile)
        build = partial(install.helper_plan, args.command, spec, key=key, force=args.force)
        result, _ = install.run_helper(home, build, dry_run=args.dry_run)
        if not args.dry_run and args.command == install.INSTALL:
            install.record_offer(home, install.offer_key(HELPER, profile, home / mapping.CLAUDE_DIR))
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = install.describe(result, dry_run=args.dry_run)
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif result.changes:
        lines.append("Start a new Claude Code session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if result.conflicts else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
