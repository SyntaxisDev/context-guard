"""The plugin route to BRIEF access: offer an adapter's access helper, run its command, change the access.

BRIEFs live outside the workspace, so a runtime asks before each save. Installing a plugin cannot change that. A
plugin therefore offers a command once, and only that command, run by the user or with their consent, grants the
access. The adapter says what the access is; this module owns the command line, the order of the change and the
record that the step was offered.
"""

import argparse
import os
import shlex
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TextIO

from core import briefs, config as config_mod, install, installation
from core.install_spec import InstallSpec
from core.package import LAUNCHER

EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


@dataclass(frozen=True)
class AccessHelper:
    """The access helper of one runtime's plugin, `adapters/<runtime>/access.py`.

    Attributes:
        name: The helper's id in the installation record and in offer markers.
        runtime: The runtime id.
        runtime_name: The runtime's display name.
        directory: The runtime's default configuration directory, relative to the user home.
    """

    name: str
    runtime: str
    runtime_name: str
    directory: str

    def offer_key(self, home: Path, profile: Path) -> str:
        """Name the marker recording that the helper was offered to a profile.

        Args:
            home: The user home.
            profile: The resolved profile directory.

        Returns:
            The marker name from `install.offer_key`.
        """
        return install.offer_key(self.name, profile, home / self.directory)

    def command(self, kit: Path) -> str:
        """Build the command that grants the access.

        Args:
            kit: Root of the running package, which has the launcher.

        Returns:
            The absolute shell command.
        """
        launcher = shlex.quote(str(kit / LAUNCHER))
        return f"sh {launcher} adapters/{self.runtime}/access.py {install.INSTALL}"


def offerable(home: Path, helper: AccessHelper, profile: Path) -> bool:
    """Tell whether the helper was neither used for nor offered to a profile; read-only and failing closed.

    Args:
        home: The user home holding the installation record.
        helper: The runtime's access helper.
        profile: The resolved profile directory.

    Returns:
        False when the installation record holds the helper or a script install with orchestration for the profile
        or cannot be read, or when the offer marker exists.
    """
    recorded = installation.has_setup(
        installation.peek(home), helper.runtime, profile, helper.name, installation.ORCHESTRATION
    )
    return recorded is False and not install.offer_marker(home, helper.offer_key(home, profile)).exists()


def retire(home: Path, helper: InstallSpec, key: tuple, *, dry_run: bool) -> list[install.Plan]:
    """Reverse what an earlier version's access helper recorded; its edited parts stay as conflicts.

    An unreadable record raises `installation.RecordError`.

    Args:
        home: The user home holding the installation record.
        helper: The earlier helper's spec, which may name nothing but its id.
        key: The earlier helper's record key from `install.helper_key`.
        dry_run: Whether to only plan.

    Returns:
        The plan, or nothing when that helper has no record.
    """
    if installation.find(installation.load(home), key) is None:
        return []
    result, _ = install.run_helper(
        home, lambda record: install.plan_uninstall(helper, record, key, home), dry_run=dry_run
    )
    return [result]


def change(
    home: Path, command: str, spec: InstallSpec, runtime: str, profile: Path, store: Path | None, *, dry_run: bool
) -> list[install.Plan]:
    """Install or uninstall a profile's access to the BRIEF store.

    The helper that `spec.retired_helper` names goes first, so what it left cannot conflict with the new
    access. An install that gives access first creates the store, so a store that cannot be used leaves no access
    behind; its OSError propagates. An unreadable record raises `installation.RecordError`.

    Args:
        home: The user home holding the installation record.
        command: `install.INSTALL` or `install.UNINSTALL`.
        spec: The access helper's spec; its runtime is the helper's id.
        runtime: The runtime whose profile changes.
        profile: The resolved runtime profile directory.
        store: The BRIEF store, or None when `spec` gives no access to it.
        dry_run: Whether to only plan.

    Returns:
        The plans in the order they were applied.
    """
    if command == install.INSTALL and store is not None and not dry_run:
        briefs.ensure_directory(store)
    plans = []
    if spec.retired_helper is not None:
        old = install.helper_key(spec.retired_helper.runtime, runtime, profile)
        plans = retire(home, spec.retired_helper, old, dry_run=dry_run)
    build = partial(
        install.helper_plan, command, spec, key=install.helper_key(spec.runtime, runtime, profile), home=home
    )
    result, _ = install.run_helper(home, build, dry_run=dry_run)
    return [*plans, result]


def parser(summary: str) -> argparse.ArgumentParser:
    """Build the command-line parser.

    Args:
        summary: The helper's description in the usage text.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(prog="access.py", description=summary)
    result.add_argument("command", choices=(install.INSTALL, install.UNINSTALL))
    result.add_argument("--home", type=Path, help="home directory to act on (default: the user home)")
    result.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    return result


def main(
    helper: AccessHelper,
    kit: Path,
    summary: str,
    profile_dir: Callable[[Path, Mapping[str, str]], Path],
    load_config: Callable[[Path, Mapping[str, str]], dict],
    build: Callable[[Path, dict, Path], InstallSpec],
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
) -> int:
    """Run the helper's command; expected failures print one stderr line.

    Args:
        helper: The runtime's access helper.
        kit: Root of the running package.
        summary: The helper's description in the usage text.
        profile_dir: Resolve the profile for a home and environment; it may raise ValueError.
        load_config: Load the runtime's configuration for a home and environment.
        build: Plan the access and nothing else for a home, configuration and profile.
        argv: The arguments without the program name, or None for `sys.argv`.
        environ: Environment to read; None reads the process environment.
        out: Where the plan is printed, or None for stdout.

    Returns:
        EXIT_OK, EXIT_ISSUES when conflicts were kept, or EXIT_ERROR.
    """
    args = parser(summary).parse_args(argv)
    environment = os.environ if environ is None else environ
    home = args.home.expanduser().absolute() if args.home else config_mod.resolve_home(kit, environment)
    try:
        home = install.locate(home)
        profile = profile_dir(home, environment)
        config = load_config(home, environment)
        spec = build(home, config, profile)
        store = config_mod.brief_dir(config, home) if config["brief_access"]["enabled"] else None
        plans = change(home, args.command, spec, helper.runtime, profile, store, dry_run=args.dry_run)
        if not args.dry_run and args.command == install.INSTALL:
            install.record_offer(home, helper.offer_key(home, profile))
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = [line for plan in plans for line in install.describe(plan, dry_run=args.dry_run)]
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif any(plan.changes for plan in plans):
        lines.append(f"Start a new {helper.runtime_name} session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if any(plan.conflicts for plan in plans) else EXIT_OK
