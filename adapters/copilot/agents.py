"""Install or remove namespaced Copilot plugin role preferences.

Run explicitly through the packaged launcher. Only model, effort and context preferences in
settings.json are merged; hooks, agent files, permissions and trust are never written.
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

from adapters.copilot import hooks, mapping  # noqa: E402
from core import config as config_mod, install  # noqa: E402
from core.install_spec import InstallSpec  # noqa: E402

HELPER = "copilot-plugin-profiles"
COMMANDS = (install.INSTALL, install.UNINSTALL)
EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


def agents_spec(config: dict, profile: Path) -> InstallSpec:
    """Plan only namespaced model, effort and context preferences.

    The installer binds the merge to the preferences this helper's record entry says it wrote.

    Args:
        config: Loaded Copilot adapter configuration.
        profile: The selected Copilot home.

    Returns:
        The reversible preference merge.
    """
    entries = mapping.subagent_settings(config, mapping.PLUGIN_PREFIX)
    return InstallSpec(runtime=HELPER, json_merges=[mapping.subagent_merge(profile / mapping.SETTINGS_FILE, entries)])


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(prog="agents.py", description=__doc__.splitlines()[0])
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
        profile = mapping.profile_dir(home, environment)
        spec = agents_spec(hooks.load_config(home, environment), profile)
        key = install.helper_key(HELPER, mapping.RUNTIME, profile)
        build = partial(install.helper_plan, args.command, spec, key=key)
        result, _ = install.run_helper(home, build, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = install.describe(result, dry_run=args.dry_run)
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif result.changes:
        lines.append("Start a new Copilot session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if result.conflicts else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
