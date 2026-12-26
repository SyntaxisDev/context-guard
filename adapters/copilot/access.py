"""Explicitly grant or retire handoff directory access for one Copilot workspace.

Only permissions-config.json locations[workspace].allowed_directories is changed. The grant is
recorded as this workspace's helper entry of the installation record, so uninstall removes the
directory only when this helper added it; a pre-existing identical entry stays. Tool approval and
hook trust remain separate native controls.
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
from core import config as config_mod, install, installation  # noqa: E402
from core.install_spec import Grant, InstallSpec  # noqa: E402

PERMISSIONS_FILE = "permissions-config.json"
HELPER = "copilot-workspace-access"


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


def access_spec(command: str, home: Path, root: Path, workspace: Path, config: dict) -> InstallSpec:
    """Describe the workspace's handoff directory grant.

    Uninstall, and install while `handoff_access.enabled` is false, want no grant, so planning
    retires only the grant this workspace's record entry owns.

    Args:
        command: Install or uninstall.
        home: Explicit user home holding configuration.
        root: The resolved Copilot home holding the permissions file.
        workspace: The canonical workspace directory.
        config: Loaded Copilot adapter configuration.

    Returns:
        The spec; an install of an enabled grant raises ValueError from `directory` when the
        handoff directory does not exist.
    """
    if command == install.UNINSTALL or not config["handoff_access"]["enabled"]:
        return InstallSpec(HELPER)
    keys = ("locations", str(workspace), "allowed_directories")
    grant = str(directory(config_mod.handoff_dir(config, home)))
    return InstallSpec(HELPER, grants=[Grant(root / PERMISSIONS_FILE, keys, grant)])


def plan(spec: InstallSpec, record: dict, key: tuple, home: Path) -> install.Plan:
    """Plan the access change against this workspace's record entry without writing anything.

    Args:
        spec: The spec from `access_spec`.
        record: The installation record as loaded.
        key: This workspace's helper key.
        home: The user home the record belongs to.

    Returns:
        An install plan, or a retirement plan when the spec wants no grant.
    """
    if spec.grants:
        return install.plan(spec, record, key, home)
    return install.plan_uninstall(spec, record, key, home)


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
    """Explain that install added no grant because handoff access is disabled.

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
        f"context-guard: handoff_access.enabled is false, so no handoff directory grant was added{retirement}. "
        "To grant it, set "
        f'"handoff_access": {{"enabled": true}} in {config_mod.user_config_file(home)}, change or remove any '
        '"runtimes": {"copilot": {"handoff_access": ...}} override there and unset '
        "CONTEXT_GUARD_HANDOFF_ACCESS_ENABLED if it is false, then rerun install."
    )


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None, out: TextIO | None = None) -> int:
    """Run explicit workspace setup, printing plans and expected failures.

    Install while `handoff_access.enabled` is false succeeds, adds no grant and prints how to
    enable it.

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
        home = install.locate(directory(args.home))
        config = hooks.load_config(home, environment)
        root = directory(mapping.profile_dir(home, environment))
        workspace = directory(args.workspace)
        spec = access_spec(args.command, home, root, workspace, config)
        key = install.helper_key(HELPER, mapping.RUNTIME, root, workspace)
        before: dict[str, bool] = {}

        def build(record: dict) -> install.Plan:
            before["present"] = owned_grant_present(record, key)
            return plan(spec, record, key, home)

        result, record = install.run_helper(home, build, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return 2
    lines = install.describe(result, dry_run=args.dry_run)
    if args.command == "install" and not config["handoff_access"]["enabled"]:
        owned = installation.find(record, key) is not None
        lines.append(disabled_notice(home, result, dry_run=args.dry_run, owned=owned, present=before["present"]))
    print("\n".join(lines), file=out or sys.stdout)
    return int(bool(result.conflicts))


if __name__ == "__main__":
    raise SystemExit(main())
