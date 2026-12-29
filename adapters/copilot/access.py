"""Explicitly grant or retire BRIEF store access for one Copilot workspace.

Only permissions-config.json locations[workspace].allowed_directories is changed. The grant is
recorded as this workspace's helper entry of the installation record, so uninstall removes the
directory only when this helper added it; a pre-existing identical entry stays. Both commands first
reverse what an earlier version's helper recorded for the workspace. Install creates the store, because
the grant names an existing directory. Tool approval and hook trust remain separate native controls.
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

from adapters.copilot import hooks, mapping  # noqa: E402
from core import access, briefs, config as config_mod, install  # noqa: E402
from core.install_spec import Grant, InstallSpec  # noqa: E402

PERMISSIONS_FILE = "permissions-config.json"
HELPER = "copilot-brief-access"
RETIRED_HELPER = "copilot-workspace-access"


def directory(path: Path) -> Path:
    """Resolve an existing directory, rejecting files and missing inputs.

    Args:
        path: Directory supplied by configuration or the caller.

    Returns:
        Its canonical absolute path.

    Raises:
        ValueError: The path is not an existing directory.
    """
    resolved = path.expanduser().resolve(strict=True)
    if not resolved.is_dir():
        msg = f"Not a directory: {resolved}"
        raise ValueError(msg)
    return resolved


def brief_store(config: dict, home: Path) -> Path:
    """Resolve the BRIEF store, which may not exist yet.

    Args:
        config: Loaded Copilot adapter configuration.
        home: Explicit user home that `~` stands for.

    Returns:
        Its canonical absolute path.

    Raises:
        ValueError: The path is something other than a directory.
    """
    store = config_mod.brief_dir(config, home).resolve()
    if store.exists() and not store.is_dir():
        msg = f"Not a directory: {store}"
        raise ValueError(msg)
    return store


def change(home: Path, root: Path, workspace: Path, store: Path | None, *, dry_run: bool) -> list[install.Plan]:
    """Apply a workspace's wanted grant after reversing what the earlier helper recorded.

    Args:
        home: The user home holding the installation record.
        root: The resolved Copilot home holding the permissions file.
        workspace: The canonical workspace directory.
        store: The BRIEF store to create and grant, or None to retire the grant this helper owns.
        dry_run: Whether to only plan.

    Returns:
        The plans in the order they were applied.
    """
    old, key = (install.helper_key(name, mapping.RUNTIME, root, workspace) for name in (RETIRED_HELPER, HELPER))
    if store is not None and not dry_run:
        briefs.ensure_directory(store)
    retired = access.retire(home, InstallSpec(RETIRED_HELPER), old, dry_run=dry_run)
    keys = ("locations", str(workspace), "allowed_directories")
    grants = [] if store is None else [Grant(root / PERMISSIONS_FILE, keys, str(store))]
    command = install.INSTALL if grants else install.UNINSTALL
    spec = InstallSpec(HELPER, grants=grants)
    result, _ = install.run_helper(
        home, lambda record: install.helper_plan(command, spec, record, key, home), dry_run=dry_run
    )
    return [*retired, result]


def disabled_notice(home: Path) -> str:
    """Explain that install added no grant because BRIEF access is disabled.

    What happened to a grant from an earlier install is for the plan to report.

    Args:
        home: The user home whose configuration disabled the grant.

    Returns:
        One line naming the setting, the user configuration file and the environment override.
    """
    return (
        "context-guard: brief_access.enabled is false, so no BRIEF directory grant was added. To grant it, set "
        f'"brief_access": {{"enabled": true}} in {config_mod.user_config_file(home)}, change or remove any '
        '"runtimes": {"copilot": {"brief_access": ...}} override there and unset '
        "CONTEXT_GUARD_BRIEF_ACCESS_ENABLED if it is false, then rerun install."
    )


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None, out: TextIO | None = None) -> int:
    """Run explicit workspace setup, printing plans and expected failures.

    Install while `brief_access.enabled` is false succeeds, adds no grant and prints how to
    enable it.

    Args:
        argv: Command-line arguments; None reads process arguments.
        environ: Configuration environment; None reads the process environment.
        out: Plan output stream; None uses stdout.

    Returns:
        Zero on success, one on conflicts, or two on invalid inputs.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=(install.INSTALL, install.UNINSTALL))
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    environment = os.environ if environ is None else environ
    try:
        home = install.locate(directory(args.home))
        config = hooks.load_config(home, environment)
        root = directory(mapping.profile_dir(home, environment))
        workspace = directory(args.workspace)
        installing, enabled = args.command == install.INSTALL, config["brief_access"]["enabled"]
        store = brief_store(config, home) if installing and enabled else None
        plans = change(home, root, workspace, store, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return 2
    lines = [line for plan in plans for line in install.describe(plan, dry_run=args.dry_run)]
    if installing and not enabled:
        lines.append(disabled_notice(home))
    print("\n".join(lines), file=out or sys.stdout)
    return int(any(plan.conflicts for plan in plans))


if __name__ == "__main__":
    raise SystemExit(main())
