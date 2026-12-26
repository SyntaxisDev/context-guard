"""The plugin route to native persistent guidance: offer the instruction entry, install it, remove it.

Plugins cannot ship always-on instructions. A plugin therefore offers a command once, and only that
command, run by the user or with their consent, writes the entry through the shared install engine.
"""

import argparse
import contextlib
import os
import shlex
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TextIO

from core import config as config_mod, install, installation, kit as kit_mod, policy
from core.compose import NOTICE, Item
from core.install_spec import InstallSpec
from core.observation import COMPACT, SESSION, Observation
from core.package import LAUNCHER

EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2
DIGEST_LENGTH = 12
OFFER = (
    "context-guard: this plugin's persistent guidance on orchestration and continuity is not in place here. A plugin "
    "cannot load it by itself; the agent gets it from {where}, which `{command}` writes and the same command with "
    "`uninstall` removes. In your reply, offer the user once to run it, and run it only if they agree."
)
RETIRED_OFFER = (
    "context-guard: an earlier version of this plugin set up role agents in {profile}, and this version no longer uses "
    "them. `{command}` removes what it set up there, except what was edited since, and puts the persistent guidance in "
    "{where} if it is missing. In your reply, offer the user once to run it, and run it only if they agree."
)


@dataclass(frozen=True)
class Entry:
    """One runtime's orchestration instruction entry in one profile.

    Attributes:
        runtime: The runtime id.
        runtime_name: The runtime's display name.
        profile: The resolved profile directory.
        default: The profile directory the user home implies, for `install.offer_key`.
        variable: The environment variable that selects the profile for the installer.
        spec: The files or text edits that hold the entry, and the plugin helper it retires.
    """

    runtime: str
    runtime_name: str
    profile: Path
    default: Path
    variable: str
    spec: InstallSpec

    @property
    def paths(self) -> list[Path]:
        """The native instruction files that hold the entry."""
        return [*self.spec.files, *(item.path for item in self.spec.text_edits)]

    @property
    def selector(self) -> str:
        """The option that names this profile to the helper, empty for the default one.

        The offered command may run where the variable that selected the profile is not set.
        """
        if self.profile.resolve() == self.default.resolve():
            return ""
        return f" --profile {shlex.quote(str(self.profile))}"

    @property
    def offer_key(self) -> str:
        """The once-only identity of offering this entry's text to this profile; changed text is offered again."""
        text = "".join([*self.spec.files.values(), *(item.block for item in self.spec.text_edits)])
        name = f"{helper_name(self.runtime)}-{install.digest(text)[:DIGEST_LENGTH]}"
        return install.offer_key(name, self.profile, self.default)

    @property
    def retired_offer_key(self) -> str:
        """The once-only identity of offering this profile to remove what the retired helper set up."""
        return install.offer_key(f"{helper_name(self.runtime)}-retired-helper", self.profile, self.default)

    def retired_key(self, record: dict) -> tuple | None:
        """Find what the retired helper still owns in this profile.

        Args:
            record: The installation record.

        Returns:
            The helper's record key, or None when there is nothing to remove.
        """
        return install.retired_key(self.spec, record, self.runtime, self.profile)


def helper_name(runtime: str) -> str:
    """Name the plugin helper that installs a runtime's instruction entry.

    Args:
        runtime: The runtime id.

    Returns:
        The helper's name in the installation record.
    """
    return f"{runtime}-instructions"


def present(spec: InstallSpec) -> bool:
    """Tell whether the profile already holds the entry, reading through symlinks.

    Args:
        spec: The files or text edits that hold the entry.

    Returns:
        True when every file has its text and every edit is in place; unreadable ones are not.
    """
    try:
        return all(install.read_text(path) == text for path, text in spec.files.items()) and all(
            item.apply(text) == text
            for item, text in ((item, install.read_text(item.path) or "") for item in spec.text_edits)
        )
    except ValueError:
        return False


def provided(record: dict | None, entry: Entry) -> bool | None:
    """Tell whether a script install provides the entry.

    Args:
        record: The installation record, or None when it cannot be read.
        entry: The runtime's entry.

    Returns:
        Whether it does, or None when the record cannot tell.
    """
    return installation.has_setup(record, entry.runtime, entry.profile, None, installation.ORCHESTRATION)


def offers(home: Path, kit: Path, entry: Entry) -> tuple[Item, ...]:
    """Offer to install the entry and to remove what a retired helper set up; read-only and failing closed.

    Each is offered once per profile, the entry once per text.

    Args:
        home: Home directory of the context-guard install.
        kit: Root of the running package.
        entry: The runtime's entry.

    Returns:
        One notice per offer, keyed by its identity. The entry is not offered when a script install provides
        it or it is already present; nothing is offered twice or when the record cannot be read.
    """
    record = installation.peek(home)
    if record is None:
        return ()
    due = []
    if not provided(record, entry) and not present(entry.spec):
        due.append((OFFER, entry.offer_key))
    if entry.retired_key(record) is not None:
        due.append((RETIRED_OFFER, entry.retired_offer_key))
    launcher = shlex.quote(str(kit / LAUNCHER))
    command = f"sh {launcher} adapters/{entry.runtime}/instructions.py install{entry.selector}"
    where = " and ".join(f"`{path}`" for path in entry.paths)
    return tuple(
        Item(NOTICE, text.format(command=command, where=where, profile=f"`{entry.profile}`"), key=key)
        for text, key in due
        if not install.offer_marker(home, key).exists()
    )


def contribution(obs: Observation, home: Path, kit: Path, entry: Callable[[], Entry]) -> policy.Contribution:
    """Contribute the offers on a main session start or compaction of a packaged plugin.

    Args:
        obs: The observation being answered.
        home: Home directory of the context-guard install.
        kit: Root of the running package; only a packaged plugin has the launcher the offered command runs.
        entry: Builds the runtime's entry; called only when an offer is possible.

    Returns:
        The offers and their markers, or nothing. An unwritable marker repeats its offer.
    """
    if obs.is_subagent or obs.event not in (SESSION, COMPACT) or not (kit / LAUNCHER).is_file():
        return policy.NO_CONTRIBUTION
    items = offers(home, kit, entry())
    if not items:
        return policy.NO_CONTRIBUTION

    def settle(selected: frozenset[str]) -> None:
        """Record the delivered offers.

        Args:
            selected: Keys of every delivered item, other contributors' included.
        """
        with contextlib.suppress(OSError):
            for item in items:
                if item.key in selected:
                    install.record_offer(home, item.key)

    return policy.Contribution(items=items, settle=settle)


def script_agents(home: Path, entry: Entry, record: dict) -> list[install.Conflict]:
    """Report the role agents of an earlier version that a script install owns, which only that install removes.

    Args:
        home: The user home holding the installation record.
        entry: The runtime's entry.
        record: The installation record as loaded.

    Returns:
        One conflict naming what it still records and the command that removes it, or none.
    """
    identity = {"runtime": entry.runtime, "profile": str(entry.profile), "component": installation.ORCHESTRATION}
    target = installation.find(record, installation.entry_key(installation.TARGETS, identity)) or {}
    paths = [Path(name) for name in target.get("files", {})]
    names = sorted(path.name for path in paths if path.parent == entry.profile / "agents")
    names += [Path(name).name for name, merge in target.get("merges", {}).items() if merge.get("installed")]
    if not names:
        return []
    command = (
        f"{entry.variable}={shlex.quote(str(entry.profile))} uv run --python 3.14 python cli.py install --runtime "
        f"{entry.runtime} --component {installation.ORCHESTRATION} --home {shlex.quote(str(home))}"
    )
    message = (
        f"the context-guard installer still owns role agents of an earlier version here ({', '.join(names)}); left to "
        f"it: update it with `{kit_mod.update_command(home, kit_mod.kit_dir(home))}`, or run `{command}` from a "
        "checkout of this version"
    )
    return [install.Conflict(entry.profile, message)]


def helper_plan(home: Path, command: str, entry: Entry, record: dict) -> install.Plan:
    """Plan the helper's change; an entry a script install provides is left to that install.

    A helper record beside it, left by an interrupted adoption, stays for the script install to adopt.

    Args:
        home: The user home holding the installation record.
        command: install.INSTALL or install.UNINSTALL.
        entry: The runtime's entry.
        record: The installation record as loaded.

    Returns:
        The plan, whose note says when the script install keeps the entry; role agents it still owns conflict.
    """
    key = install.helper_key(helper_name(entry.runtime), entry.runtime, entry.profile)
    if not provided(record, entry):
        return install.helper_plan(command, replace(entry.spec, runtime=key[1]), record, key, home)
    plan = install.Plan(key, helper_name(entry.runtime), entry=installation.find(record, key))
    message = "provided by the context-guard installer; update or remove it there"
    plan.notes += [install.Conflict(path, message) for path in entry.paths]
    plan.conflicts += script_agents(home, entry, record)
    return plan


def change_profile(home: Path, command: str, entry: Entry, *, dry_run: bool) -> list[install.Plan]:
    """Install or remove the entry, then remove what a retired helper set up, and mark both as offered.

    Args:
        home: The user home holding the installation record.
        command: install.INSTALL or install.UNINSTALL.
        entry: The runtime's entry.
        dry_run: Whether to only plan.

    Returns:
        The entry's plan and, when the record holds a retired helper, the plan that removes it.
    """
    result, record = install.run_helper(home, partial(helper_plan, home, command, entry), dry_run=dry_run)
    plans, offered = [result], []
    if command == install.INSTALL and not result.conflicts and not provided(record, entry):
        offered.append(entry.offer_key)
    retired = entry.retired_key(record)
    if retired is not None:
        build = partial(install.plan_uninstall, entry.spec.retired_helper, key=retired, home=home)
        plans.append(install.run_helper(home, build, dry_run=dry_run)[0])
        offered.append(entry.retired_offer_key)
    if not dry_run:
        for key in offered:
            install.record_offer(home, key)
    return plans


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(
        prog="instructions.py", description="Install or remove context-guard's persistent guidance for a plugin."
    )
    result.add_argument("command", choices=(install.INSTALL, install.UNINSTALL))
    result.add_argument("--home", type=Path, help="home directory to act on (default: the user home)")
    result.add_argument("--profile", type=Path, help="runtime profile to act on (default: as the runtime selects)")
    result.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    return result


def main(
    kit: Path,
    profile_dir: Callable[[Path, Mapping[str, str]], Path],
    build: Callable[[Path, Path], Entry],
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
) -> int:
    """Run the helper's command; expected failures print one stderr line.

    Args:
        kit: Root of the running package.
        profile_dir: Resolve the profile for a home and environment, unless `--profile` names it; it may
            raise ValueError.
        build: Build the runtime's entry for a home and profile.
        argv: The arguments without the program name, or None for `sys.argv`.
        environ: Environment to read; None reads the process environment.
        out: Where the plan is printed, or None for stdout.

    Returns:
        EXIT_OK, EXIT_ISSUES when conflicts were kept, or EXIT_ERROR.
    """
    args = parser().parse_args(argv)
    environment = os.environ if environ is None else environ
    home = args.home.expanduser().absolute() if args.home else config_mod.resolve_home(kit, environment)
    try:
        home = install.locate(home)
        chosen = args.profile and install.profile_directory(args.profile.expanduser())
        profile = chosen or profile_dir(home, environment)
        entry = build(home, profile)
        plans = change_profile(home, args.command, entry, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    lines = [line for plan in plans for line in install.describe(plan, dry_run=args.dry_run)]
    if args.dry_run:
        lines.append("Dry run: nothing was written.")
    elif any(plan.changes for plan in plans):
        lines.append(f"Start a new {entry.runtime_name} session to load the change.")
    print("\n".join(lines), file=out or sys.stdout)
    return EXIT_ISSUES if any(plan.conflicts for plan in plans) else EXIT_OK
