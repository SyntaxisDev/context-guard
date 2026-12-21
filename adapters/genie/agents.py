"""Install or remove the context-guard role agents for a Genie plugin: `python agents.py install|uninstall`.

Genie plugins cannot ship agents, so a plugin user who wants the named roles runs this through the
packaged launcher. It writes only the role agent TOMLs, rendered as the script installer renders
them, into `$GENIE_HOME/agents` (else `~/.genie/agents`), and records them as this helper's
entry of the installation record so uninstall removes only what it wrote. Edited files conflict and
are kept unless forced; agent files another recorded install owns (the script install) are left to it.
Install also creates the profile-specific offer marker, so the SessionStart
hook never offers the step again.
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

from adapters.genie import hooks, mapping  # noqa: E402
from core import config as config_mod, install, render  # noqa: E402
from core.install_spec import InstallSpec  # noqa: E402

HELPER = mapping.PLUGIN_AGENTS
COMMANDS = (install.INSTALL, install.UNINSTALL)
EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


def agents_spec(config: dict, profile: Path) -> InstallSpec:
    """Plan the role agent files and nothing else.

    Args:
        config: Loaded Genie adapter configuration.
        profile: The selected Genie home.

    Returns:
        The install spec owning one agent TOML per role.
    """
    directory = profile / "agents"
    agents = render.render_agents(mapping.runtime_mapping(config))
    return InstallSpec(runtime=HELPER, files={directory / Path(item.path).name: item.text for item in agents})


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(prog="agents.py", description=__doc__.splitlines()[0])
    result.add_argument("command", choices=COMMANDS)
    result.add_argument("--home", type=Path, help="home directory to act on (default: the user home)")
    result.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    result.add_argument("--force", action="store_true", help="replace or remove edited agent files, keeping backups")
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
        spec = agents_spec(hooks.load_config(home, environment), profile)
        key = install.helper_key(HELPER, mapping.RUNTIME, profile)
        build = partial(install.helper_plan, args.command, spec, key=key, force=args.force)
        result, _ = install.run_helper(home, build, dry_run=args.dry_run)
        if not args.dry_run and args.command == install.INSTALL:
            install.record_offer(home, hooks.offer_identity(home, profile, HELPER))
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = install.describe(result, dry_run=args.dry_run)
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif result.changes:
        lines.append("Start a new Genie session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if result.conflicts else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
