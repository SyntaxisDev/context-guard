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
from core import access, briefs, config as config_mod, install, installation  # noqa: E402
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


def change(
    home: Path, root: Path, workspace: Path, store: Path | None, *, dry_run: bool
) -> tuple[list[install.Plan], dict[str, bool]]:
    """Apply a workspace's wanted grant after reversing what the earlier helper recorded.

    Args:
        home: The user home holding the installation record.
        root: The resolved Copilot home holding the permissions file.
        workspace: The canonical workspace directory.
        store: The BRIEF store to create and grant, or None to retire the grant this helper owns.
        dry_run: Whether to only plan.

    Returns:
        The plans in the order they were applied, and whether this workspace's grant was `owned` by the
        record and `present` in its native file before.
    """
    old, key = (install.helper_key(name, mapping.RUNTIME, root, workspace) for name in (RETIRED_HELPER, HELPER))
    if store is not None and not dry_run:
        briefs.ensure_directory(store)
    retired = access.retire(home, InstallSpec(RETIRED_HELPER), old, dry_run=dry_run)
    keys = ("locations", str(workspace), "allowed_directories")
    grants = [] if store is None else [Grant(root / PERMISSIONS_FILE, keys, str(store))]
    command = install.INSTALL if grants else install.UNINSTALL
    before: dict[str, bool] = {}

    def build(record: dict) -> install.Plan:
        """Plan the grant, noting its state before the change.

        Args:
            record: The installation record as loaded.

        Returns:
            The plan.
        """
        before["owned"] = installation.find(record, key) is not None
        before["present"] = owned_grant_present(record, key)
        return install.helper_plan(command, InstallSpec(HELPER, grants=grants), record, key, home)

    result, _ = install.run_helper(home, build, dry_run=dry_run)
    return [*retired, result], before


def owned_grant_present(record: dict, key: tuple) -> bool:
    """Tell whether a grant this workspace's record entry added is still in its native file.

    Args:
        record: The installation record as loaded.
        key: This workspace's helper key.

    Returns:
        True when an added grant's element is present, or its file cannot be read or parsed (the
        plan then reports the conflict); False when there is none or every one is absent.
    """
    entry = installation.find(record, key) or {}
    for path, merge in entry.get("merges", {}).items():
        for grant in merge.get("grants", []):
            if not grant["added"]:
                continue
            try:
                data = install.parse_object(Path(path), install.read_text(Path(path)))
                items, _ = install.grant_list(data, tuple(grant["keys"]))
            except ValueError:
                return True
            if items is not None and grant["value"] in items:
                return True
    return False


def disabled_notice(home: Path, result: install.Plan, *, dry_run: bool, owned: bool, present: bool) -> str:
    """Explain that install added no grant because BRIEF access is disabled.

    While disabled, a plan only retires the grant this workspace's record entry owns: a conflict
    keeps it, a present grant is removed and an owned grant that is no longer present was already absent.

    Args:
        home: The user home whose configuration disabled the grant.
        result: The disabled install plan.
        dry_run: Whether the plan was only previewed.
        owned: Whether this workspace's record entry existed before the plan.
        present: Whether the owned grant was in its native file before the plan, from `owned_grant_present`.

    Returns:
        One line naming the setting, the state of any owned grant, the user configuration file and
        the environment override.
    """
    retirement = ""
    if result.conflicts:
        retirement = " and the grant this helper owned could not be retired; fix the reported conflict and rerun"
    elif present:
        retirement = (
            " and this plan would retire the grant this helper owned"
            if dry_run
            else " and the grant this helper owned was retired"
        )
    elif owned:
        retirement = (
            " and the grant this helper owned was already absent; its record would be cleared"
            if dry_run
            else " and the grant this helper owned was already absent; its record was cleared"
        )
    return (
        f"context-guard: brief_access.enabled is false, so no BRIEF directory grant was added{retirement}. "
        "To grant it, set "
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
        plans, before = change(home, root, workspace, store, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return 2
    lines = [line for plan in plans for line in install.describe(plan, dry_run=args.dry_run)]
    if installing and not enabled:
        lines.append(disabled_notice(home, plans[-1], dry_run=args.dry_run, **before))
    print("\n".join(lines), file=out or sys.stdout)
    return int(any(plan.conflicts for plan in plans))


if __name__ == "__main__":
    raise SystemExit(main())
