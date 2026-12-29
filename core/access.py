"""Change a plugin user's access to the BRIEF store on behalf of an adapter's access helper."""

from functools import partial
from pathlib import Path

from core import briefs, install, installation
from core.install_spec import InstallSpec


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
