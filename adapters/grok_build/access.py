"""Explicitly grant or retire handoff directory access for one `cursor-agent` workspace.

Only workspace/.cursor/cli.json permissions.allow is changed. The grant is recorded as this
workspace's helper entry of the installation record, so uninstall removes the rule only when this
helper added it; a pre-existing identical rule stays. Native denies, readonly and protected paths
remain overrides.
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

from adapters.grok_build import hooks, mapping  # noqa: E402
from core import config as config_mod, install, installation  # noqa: E402
from core.install_spec import Grant, InstallSpec  # noqa: E402

PERMISSIONS_FILE = ".cursor/cli.json"
HELPER = "grok-build-workspace-access"
ALLOW_KEYS = ("permissions", "allow")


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


def plan(command: str, home: Path, workspace: Path, record: dict, config: dict) -> install.Plan:
    """Plan the workspace's grant against its record entry without writing anything.

    Args:
        command: Install or uninstall.
        home: Explicit user home holding configuration and the installation record.
        workspace: The canonical workspace directory.
        record: The installation record as loaded.
        config: Loaded Grok Build adapter configuration.

    Returns:
        The plan. Uninstall, and install with `handoff_access.enabled` false, add nothing and retire
        only the grant this workspace's entry owns; the disabled install also carries a note saying
        how to enable it. A missing configured handoff directory, or one naming permission pattern
        syntax, raises ValueError from `write_grant`.
    """
    path = workspace / PERMISSIONS_FILE
    key = install.helper_key(HELPER, mapping.RUNTIME, mapping.profile_dir(home), workspace)
    enabled = config["handoff_access"]["enabled"]
    if command == install.UNINSTALL or not enabled:
        owned = installation.find(record, key) is not None
        result = install.plan_uninstall(InstallSpec(HELPER), record, key)
        validate_writes(result)
        if command == install.INSTALL:
            result.notes.append(install.Conflict(path, disabled_message(home, result, owned=owned)))
        return result
    grant = write_grant(config_mod.handoff_dir(config, home))
    result = install.plan(InstallSpec(HELPER, grants=[Grant(path, ALLOW_KEYS, grant)]), record, key)
    validate_writes(result)
    result.notes.extend(access_notes(path, grant))
    return result


def disabled_message(home: Path, result: install.Plan, *, owned: bool) -> str:
    """Explain that a disabled install added no grant, and what happened to an owned one.

    Args:
        home: Explicit user home holding configuration.
        result: The retirement plan.
        owned: Whether this workspace's record entry existed before the plan.

    Returns:
        The note text, naming how to enable the grant.
    """
    retirement = ""
    if result.conflicts:
        retirement = " and the grant this helper owned could not be retired; fix the reported conflict and rerun"
    elif owned:
        retirement = " and this plan retires the grant this helper owned"
    return f"handoff_access.enabled is false, so no handoff grant was added{retirement}. " + mapping.ENABLE_HINT.format(
        config=config_mod.user_config_file(home)
    )


def validate_writes(result: install.Plan) -> None:
    """Reject readonly native files even when atomic replacement would be possible.

    Args:
        result: Planned native permission changes.

    Raises:
        PermissionError: A changed file or its nearest existing parent is readonly.
    """
    for change in result.changes:
        parent = change.path.parent
        while not parent.exists():
            parent = parent.parent
        if (change.path.exists() and not os.access(change.path, os.W_OK)) or not os.access(parent, os.W_OK):
            msg = f"Permission denied: readonly native configuration {change.path}"
            raise PermissionError(msg)


def write_grant(path: Path) -> str:
    """Encode one literal existing directory as a native Write subtree rule.

    Args:
        path: Configured handoff directory.

    Returns:
        A canonical native Write permission.

    Raises:
        ValueError: The directory name contains native permission pattern syntax.
    """
    resolved = directory(path)
    if any(character in str(resolved) for character in "*?[]{}()"):
        msg = "Handoff directory contains permission pattern syntax; choose a literal directory path"
        raise ValueError(msg)
    return f"Write({resolved / '**'})"


def access_notes(path: Path, grant: str) -> list[install.Conflict]:
    """Report native overrides without changing them or claiming effective approval.

    Args:
        path: Project CLI configuration file.
        grant: Proposed Write directory permission.

    Returns:
        Native override diagnostics, including potentially overlapping denies.
    """
    notes = [
        install.Conflict(
            path,
            "Native readonly, protected paths and ignore rules still override Write grants; "
            "desktop app External-File Protection is unchanged.",
        )
    ]
    try:
        data = install.parse_object(path, install.read_text(path))
    except ValueError:
        return notes
    permissions = data.get("permissions", {})
    denied = permissions.get("deny", []) if isinstance(permissions, dict) else []
    if not isinstance(denied, list):
        return notes
    directory_path = grant.removeprefix("Write(").removesuffix("/**)")
    for rule in denied:
        if not isinstance(rule, str) or not rule.startswith("Write(") or not rule.endswith(")"):
            continue
        pattern = rule[6:-1]
        prefix = pattern
        for wildcard in "*?[{":
            prefix = prefix.split(wildcard, 1)[0]
        if not prefix or directory_path.startswith(prefix) or prefix.startswith(directory_path + "/"):
            notes.append(install.Conflict(path, f"Potential conflicting deny retained (native deny wins): {rule}"))
    return notes


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None, out: TextIO | None = None) -> int:
    """Run explicit workspace setup, printing plans and expected failures.

    Args:
        argv: Command-line arguments; None reads process arguments.
        environ: Configuration environment; None reads the process environment.
        out: Plan output stream; None uses stdout.

    Returns:
        Zero on success, one on conflicts, or two on invalid inputs.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("install", "uninstall"))
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    environment = os.environ if environ is None else environ
    try:
        home = directory(args.home)
        workspace = directory(args.workspace)
        config = hooks.load(home, environment)
        build = partial(plan, args.command, home, workspace, config=config)
        result, _ = install.run_helper(home, build, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return 2
    print("\n".join(install.describe(result, dry_run=args.dry_run)), file=out or sys.stdout)
    return int(bool(result.conflicts))


if __name__ == "__main__":
    raise SystemExit(main())
