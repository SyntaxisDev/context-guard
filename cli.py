#!/usr/bin/env python3
"""context-guard install|uninstall|doctor|status|package|update for Cursor, Codex, Genie and Claude Code.

Exit codes: 0 success, 1 conflicts were skipped or doctor found problems, 2 the command
could not run (bad arguments, missing adapter mapping, unreadable installation record, no usable
interpreter, I/O error). Mutating and reporting commands read the installation record once
(`core.installation`); an unreadable record is reported with its path and never overwritten.
Hook trust is never written: review new hooks through each runtime's own controls.
`package` renders a self-contained plugin into <--out>/<runtime> instead of installing into a
home; its --set values are baked into the package rather than written to the user config.
"""

import argparse
import datetime as dt
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TextIO

from adapters.registry import discover
from core import build_info, config, events, install, installation, kit, package, releases, retire
from core.install_spec import InstallSpec
from core.state import directory_lock, file_lock, read_json, write_json

ROOT = Path(__file__).resolve().parent
RUNTIMES = tuple(discover())
COMMANDS = ("install", "uninstall", "doctor", "status", "package", "update")
COMPONENTS = ("orchestration",)
RECOVERY_HINT = (
    "If an install or update was interrupted, rerun `install` (or `update --apply`) to complete the "
    "interrupted operation, or use --force to remove the kept files."
)
EXIT_OK, EXIT_ISSUES, EXIT_ERROR = 0, 1, 2


class CliError(Exception):
    """A user-facing failure; main prints it and exits with EXIT_ERROR."""


def import_mapping(runtime: str) -> ModuleType:
    """Import a runtime's adapter mapping.

    Args:
        runtime: The runtime name.

    Returns:
        The `adapters.<runtime>.mapping` module.
    """
    return importlib.import_module(discover()[runtime].mapping)


def import_plugin(runtime: str) -> ModuleType:
    """Import a runtime's plugin package spec.

    Args:
        runtime: The runtime name.

    Returns:
        The `adapters.<runtime>.plugin` module.
    """
    return importlib.import_module(f"adapters.{runtime}.plugin")


@dataclass(frozen=True)
class Context:
    """What every command needs: the target home, the source checkout and injectable loaders.

    Attributes:
        home: The home directory to install into.
        source: The source checkout the kit and packages are built from.
        toolchain: Interpreter discovery and venv creation.
        load_mapping: Import a runtime's adapter mapping.
        out: Where user-facing lines are printed.
        load_plugin: Import a runtime's plugin package spec.
    """

    home: Path
    source: Path
    toolchain: kit.Toolchain
    load_mapping: Callable[[str], ModuleType]
    out: TextIO
    load_plugin: Callable[[str], ModuleType] = import_plugin

    @property
    def kit(self) -> Path:
        """The kit directory in the home."""
        return kit.kit_dir(self.home)

    def say(self, *lines: str) -> None:
        """Print lines to the command output.

        Args:
            *lines: The lines, each printed on its own.
        """
        for line in lines:
            print(line, file=self.out)


def target_key(runtime: str, profile: Path) -> tuple:
    """Build the installation record key of a script target.

    Args:
        runtime: The runtime name.
        profile: The resolved runtime profile directory.

    Returns:
        The target's record key.
    """
    return installation.entry_key(installation.TARGETS, {"runtime": runtime, "profile": str(profile)})


@dataclass(frozen=True)
class Target:
    """One script target: a runtime profile and the components installed into it.

    Attributes:
        runtime: The runtime name.
        profile: The resolved runtime profile directory everything is rendered into.
        components: The selected components, in COMPONENTS order.
    """

    runtime: str
    profile: Path
    components: tuple[str, ...] = COMPONENTS

    @property
    def key(self) -> tuple:
        """The target's installation record key."""
        return target_key(self.runtime, self.profile)


def recorded_targets(record: dict) -> list[Target]:
    """List every script target the record holds, with its recorded profile and components.

    Args:
        record: The installation record.

    Returns:
        The targets, in record order.
    """
    return [
        Target(entry["runtime"], Path(entry["profile"]), tuple(entry["components"]))
        for entry in installation.targets(record)
    ]


def runtime_mapping(ctx: Context, runtime: str) -> ModuleType:
    """Import a runtime's adapter mapping for a command.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The mapping module.

    Raises:
        CliError: The mapping cannot be imported.
    """
    try:
        return ctx.load_mapping(runtime)
    except ImportError as exc:
        msg = f"adapters/{runtime}/mapping.py is unavailable: {exc}"
        raise CliError(msg) from exc


def selected_profile(ctx: Context, runtime: str) -> Path:
    """Resolve the runtime profile directory the environment selects.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The absolute, resolved profile directory.

    Raises:
        CliError: The mapping has no profile resolver or the environment names an invalid directory.
    """
    mapping = runtime_mapping(ctx, runtime)
    try:
        resolve = mapping.profile_dir
    except AttributeError as exc:
        msg = f"adapters/{runtime}/mapping.py is unavailable: {exc}"
        raise CliError(msg) from exc
    try:
        return Path(resolve(ctx.home))
    except ValueError as exc:
        msg = f"{runtime}: cannot resolve the install profile: {exc}"
        raise CliError(msg) from exc


def runtime_sources(ctx: Context, runtime: str) -> config.ConfigSources:
    """Collect the config layers for one runtime.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The defaults, the adapter config when the source has one, and the user config.
    """
    adapter = ctx.source / "adapters" / runtime / "config.json"
    return config.sources_for(runtime, ctx.home, adapter if adapter.is_file() else None)


def runtime_config(ctx: Context, runtime: str) -> dict:
    """Load the effective config for one runtime.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The merged config.
    """
    return config.load_config(runtime_sources(ctx, runtime))


def runtime_spec(ctx: Context, runtime: str, profile: Path) -> InstallSpec:
    """Render one runtime's install spec into a profile through its adapter mapping.

    Args:
        ctx: The command context.
        runtime: The runtime name.
        profile: The profile directory to render into; the environment is not consulted.

    Returns:
        The spec, which targets the kit and its venv python.

    Raises:
        CliError: The mapping is unavailable, cannot render, or returns another runtime's spec.
    """
    mapping = runtime_mapping(ctx, runtime)
    try:
        build = mapping.install_spec
    except AttributeError as exc:
        msg = f"adapters/{runtime}/mapping.py is unavailable: {exc}"
        raise CliError(msg) from exc
    try:
        spec = build(ctx.home, ctx.kit, kit.venv_python(ctx.kit), runtime_config(ctx, runtime), profile)
    except ValueError as exc:
        msg = f"{runtime}: cannot render the install: {exc}"
        raise CliError(msg) from exc
    if spec.runtime != runtime:
        msg = f"adapters/{runtime}/mapping.py returned a spec for {spec.runtime!r}"
        raise CliError(msg)
    return spec


def kit_spec(ctx: Context) -> InstallSpec:
    """Describe the kit install from the context's source checkout.

    Args:
        ctx: The command context.

    Returns:
        The kit's install spec.
    """
    return kit.kit_spec(ctx.kit, ctx.source)


def report(ctx: Context, plans: list[install.Plan], *, dry_run: bool) -> bool:
    """Print every plan.

    Args:
        ctx: The command context.
        plans: The plans to describe.
        dry_run: Whether to phrase changes as what would happen.

    Returns:
        Whether any conflict was skipped.
    """
    for plan in plans:
        ctx.say(*install.describe(plan, dry_run=dry_run))
    return any(plan.conflicts for plan in plans)


def install_plans(ctx: Context, record: dict, targets: list[Target], *, force: bool) -> list[install.Plan]:
    """Plan the kit install and every target install.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        targets: The targets to install, each rendered into its own profile.
        force: Whether to replace user-edited files.

    Returns:
        The kit plan first, then one plan per target.
    """
    extra = {"source": str(ctx.source), **build_info.identify(ctx.source)}
    plans = [install.plan(kit_spec(ctx), record, installation.KIT_KEY, force=force, extra=extra)]
    plans += [
        install.plan(
            runtime_spec(ctx, target.runtime, target.profile),
            record,
            target.key,
            force=force,
            extra={"components": list(target.components)},
        )
        for target in targets
    ]
    return plans


def install_targets(
    ctx: Context, record: dict, targets: list[Target], *, dry_run: bool, force: bool, require_clean: bool
) -> int:
    """Install the kit, its venv and the given targets.

    Args:
        ctx: The command context.
        record: The installation record as loaded, under the home lock unless this is a dry run.
        targets: The targets to install.
        dry_run: Whether to only print the plan.
        force: Whether to replace user-edited files, keeping backups.
        require_clean: Whether any conflict prevents all writes.

    Returns:
        EXIT_ISSUES when conflicts were skipped, otherwise EXIT_OK.
    """
    plans = install_plans(ctx, record, targets, force=force)
    conflicts = report(ctx, plans, dry_run=dry_run)
    if require_clean and conflicts:
        return EXIT_ISSUES
    base = kit.venv_base(ctx.kit, ctx.toolchain)
    if dry_run:
        venv = f"would create {kit.venv_dir(ctx.kit)} from {base}" if base else "kit venv is usable"
        ctx.say(f"[kit] {venv}", "Dry run: nothing was written.")
        return EXIT_ISSUES if conflicts else EXIT_OK
    backups = install.backup_dir(ctx.home)
    install.apply(plans[0], ctx.home, backups)
    python = kit.create_kit_venv(ctx.kit, base, ctx.toolchain) if base else kit.venv_python(ctx.kit)
    for plan in plans[1:]:
        install.apply(plan, ctx.home, backups)
    ctx.say(
        f"[kit] hooks run {python}",
        f"Installed {', '.join(dict.fromkeys(target.runtime for target in targets))}. Start a new session to "
        "load the hooks; hook trust is unchanged, review new hooks in each runtime.",
    )
    if conflicts:
        ctx.say("Some files were skipped because of conflicts (see above).")
    return EXIT_ISSUES if conflicts else EXIT_OK


def cmd_install(
    ctx: Context, runtimes: tuple[str, ...], components: tuple[str, ...], *, dry_run: bool, force: bool
) -> int:
    """Install the kit and the given components into each runtime's selected profile.

    A target keeps the components it already records; the requested ones are added.

    Args:
        ctx: The command context.
        runtimes: The runtimes to install.
        components: The components to add.
        dry_run: Whether to only print the plan.
        force: Whether to replace user-edited files, keeping backups.

    Returns:
        EXIT_ISSUES when conflicts were skipped, otherwise EXIT_OK.
    """
    record = installation.load(ctx.home)
    targets = []
    for runtime in runtimes:
        profile = selected_profile(ctx, runtime)
        held = installation.find(record, target_key(runtime, profile)) or {}
        wanted = {*held.get("components", []), *components}
        targets.append(Target(runtime, profile, tuple(name for name in COMPONENTS if name in wanted)))
    return install_targets(ctx, record, targets, dry_run=dry_run, force=force, require_clean=False)


def reinstall_recorded(ctx: Context, record: dict, targets: list[Target], *, require_clean: bool) -> int:
    """Reinstall recorded targets from the context's source with their recorded profiles and components.

    Args:
        ctx: The command context; the caller holds the home lock.
        record: The installation record as loaded under that lock.
        targets: The recorded targets to reinstall.
        require_clean: Whether any conflict prevents all writes.

    Returns:
        The install exit code.

    Raises:
        CliError: Nothing is script-installed, or a target's runtime is unknown to this installer.
    """
    if not targets:
        msg = "nothing is script-installed in this home"
        raise CliError(msg)
    unknown = sorted({target.runtime for target in targets} - set(RUNTIMES))
    if unknown:
        msg = f"this installer cannot update the recorded {', '.join(unknown)} target(s)"
        raise CliError(msg)
    return install_targets(ctx, record, targets, dry_run=False, force=False, require_clean=require_clean)


def kit_removal(ctx: Context, record: dict, *, force: bool) -> install.Plan | None:
    """Plan removal of the kit, its venv and its bytecode caches.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        force: Whether to remove user-edited kit files.

    Returns:
        The plan, or None when the kit is not installed.
    """
    if installation.find(record, installation.KIT_KEY) is None:
        return None
    plan = install.plan_uninstall(InstallSpec(kit.KIT_RUNTIME), record, installation.KIT_KEY, force=force)
    venv = kit.venv_dir(ctx.kit)
    if venv.exists() or venv.is_symlink():
        plan.changes.append(install.Change(install.REMOVE_TREE, venv, reason="venv", backup=False))
    plan.changes += [
        install.Change(install.REMOVE_TREE, cache, reason="bytecode", backup=False)
        for cache in kit.bytecode_dirs(ctx.kit)
    ]
    if plan.entry is None:
        plan.changes += retire.kit_residue(config.kit_root(ctx.home))
    return plan


def retire_runtime(ctx: Context, record: dict, runtime: str, entry: dict, plan: install.Plan) -> None:
    """Add the removal of a runtime's session state to its uninstall plan when nothing needs it.

    It is kept while this run left the runtime's orchestration in place, while another profile
    of the runtime keeps it, or while a plugin helper of the runtime is recorded (an externally
    managed plugin may still run hooks that write it), or while the handoff store overlaps it. Offer
    markers are never removed.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        runtime: The runtime the plan uninstalls from.
        entry: The runtime target's record entry before this run.
        plan: The runtime's uninstall plan; changed in place.
    """
    kept = plan.entry is not None and installation.ORCHESTRATION in plan.entry["components"]
    others = [item for item in installation.targets(record, runtime) if item["profile"] != entry["profile"]]
    helpers = [item for item in record[installation.HELPERS] if item["runtime"] == runtime]
    had = installation.ORCHESTRATION in entry["components"]
    if kept or not had or helpers or any(installation.ORCHESTRATION in item["components"] for item in others):
        return
    settings = runtime_config(ctx, runtime)
    state = config.state_dir(settings, ctx.home, runtime)
    if retire.overlaps(config.handoff_dir(settings, ctx.home), state):
        plan.notes.append(install.Conflict(state, "handoff store overlaps session state; kept"))
        return
    changes, notes, prune = retire.session_state(config.kit_root(ctx.home), state, runtime)
    plan.changes += changes
    plan.notes += notes
    plan.prune += prune


def retire_backups(ctx: Context, record: dict, plans: list[install.Plan]) -> None:
    """Add removal of the installer's backups to the last plan once nothing is left to recover.

    Backups stay while any target, helper or kit entry remains or any plan reports a conflict. Only
    backups of safety copies of shared files are retired; backups of discarded user content,
    including the directory this run creates, stay.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        plans: This run's plans; the last one is changed in place.
    """
    kept = any(plan.entry is not None or plan.conflicts for plan in plans)
    if kept or not plans or record[installation.HELPERS]:
        return
    changes, prune = retire.backup_retirement(config.kit_root(ctx.home))
    plans[-1].changes += changes
    plans[-1].prune += prune


def uninstall_plans(
    ctx: Context, record: dict, runtimes: tuple[str, ...], components: tuple[str, ...], *, force: bool
) -> list[install.Plan]:
    """Plan removing components from each runtime's selected profile, and the kit once no target is left.

    A target left without components is removed; one that keeps some is reinstalled with them.
    Plugin helpers never keep the kit. A runtime that loses its last orchestration also loses its
    session state, and a complete removal also retires the installer's backups
    and the kit's update residue; incomplete or conflicting removals keep them.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        runtimes: The runtimes to uninstall from; ones not installed are reported.
        components: The components to remove.
        force: Whether to remove user-edited files.

    Returns:
        One plan per installed target, then the kit plan when the kit goes too.
    """
    plans = []
    for runtime in runtimes:
        profile = selected_profile(ctx, runtime)
        target = Target(runtime, profile)
        entry = installation.find(record, target.key)
        if entry is None:
            ctx.say(f"[{runtime}] not installed in {profile}")
            continue
        spec = runtime_spec(ctx, runtime, profile)
        left = [name for name in entry["components"] if name not in components]
        if left:
            plans.append(install.plan(spec, record, target.key, force=force, extra={"components": left}))
        else:
            plans.append(install.plan_uninstall(spec, record, target.key, force=force))
        retire_runtime(ctx, record, runtime, entry, plans[-1])
    removed = {plan.key for plan in plans if plan.entry is None}
    remaining = [target for target in recorded_targets(record) if target.key not in removed]
    kit_plan = None if remaining else kit_removal(ctx, record, force=force)
    plans += [kit_plan] if kit_plan else []
    if not remaining:
        retire_backups(ctx, record, plans)
    return plans


def cmd_uninstall(
    ctx: Context, runtimes: tuple[str, ...], components: tuple[str, ...], *, dry_run: bool, force: bool
) -> int:
    """Remove components from the given runtimes, and the kit once no script target is left.

    Args:
        ctx: The command context.
        runtimes: The runtimes to uninstall from.
        components: The components to remove.
        dry_run: Whether to only print the plan.
        force: Whether to remove user-edited files, keeping backups.

    Returns:
        EXIT_ISSUES when edited files were kept, otherwise EXIT_OK.
    """
    plans = uninstall_plans(ctx, installation.load(ctx.home), runtimes, components, force=force)
    conflicts = report(ctx, plans, dry_run=dry_run)
    if dry_run:
        ctx.say("Dry run: nothing was changed.")
        return EXIT_ISSUES if conflicts else EXIT_OK
    backups = install.backup_dir(ctx.home)
    for plan in plans:
        install.apply(plan, ctx.home, backups)
    if conflicts:
        ctx.say(f"Edited files were kept (see above). {RECOVERY_HINT}")
    return EXIT_ISSUES if conflicts else EXIT_OK


def kit_problems(ctx: Context, record: dict) -> list[str]:
    """Check the kit files, its interpreter and whether its source moved on.

    Args:
        ctx: The command context.
        record: The installation record.

    Returns:
        One message per problem.
    """
    entry = installation.find(record, installation.KIT_KEY)
    python = kit.venv_python(ctx.kit)
    problems = install.doctor(kit_spec(ctx), record, installation.KIT_KEY, ctx.kit, python)
    if entry:
        found = [kit.interpreter_problem(python, ctx.toolchain), stale_kit_problem(ctx, entry)]
        problems += [problem for problem in found if problem]
    return problems


def stale_kit_problem(ctx: Context, entry: dict) -> str | None:
    """Report a kit whose source checkout has a different HEAD.

    Args:
        ctx: The command context.
        entry: The record's kit section.

    Returns:
        The problem with its update command, or None when the kit is current.
    """
    found = kit.behind(entry)
    if found is None:
        return None
    source, recorded, current = found
    return (
        f"installed from {source} at {recorded[:8]}, but the repo is now at {current[:8]}; "
        f"update with: {kit.update_command(ctx.home, source)}"
    )


def helper_lines(record: dict, runtimes: tuple[str, ...]) -> list[str]:
    """Describe the recorded plugin helpers of the given runtimes.

    Args:
        record: The installation record.
        runtimes: The selected runtimes.

    Returns:
        One line per helper; helpers are managed through the plugin, not by this installer.
    """
    return [
        f"[{helper['runtime']}] helper {helper['name']} in {helper['profile']}"
        + (f" for {helper['workspace']}" if helper.get("workspace") else "")
        + ": managed by the plugin, not by this installer"
        for helper in record[installation.HELPERS]
        if helper["runtime"] in runtimes
    ]


def cmd_doctor(ctx: Context, runtimes: tuple[str, ...]) -> int:
    """Report drift between the rendered install and the home for the kit and every recorded target.

    Args:
        ctx: The command context.
        runtimes: The runtimes whose recorded targets (in every profile) are checked.

    Returns:
        EXIT_ISSUES when none is installed or any problem was found, otherwise EXIT_OK.
    """
    record = installation.load(ctx.home)
    found = {kit.KIT_RUNTIME: kit_problems(ctx, record)}
    installed = [target for target in recorded_targets(record) if target.runtime in runtimes]
    ctx.say(*(f"[{rt}] not installed" for rt in runtimes if all(t.runtime != rt for t in installed)))
    for target in installed:
        spec = runtime_spec(ctx, target.runtime, target.profile)
        problems = install.doctor(spec, record, target.key, ctx.kit, kit.venv_python(ctx.kit))
        found[f"{target.runtime} {target.profile}"] = problems
    for label, problems in found.items():
        ctx.say(*([f"[{label}] {problem}" for problem in problems] or [f"[{label}] ok"]))
    ctx.say(*helper_lines(record, runtimes))
    return EXIT_ISSUES if not installed or any(found.values()) else EXIT_OK


def event_summary(ctx: Context, runtime: str) -> str:
    """Summarize a runtime's logged events.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The event count and the last event with its UTC time.
    """
    path = config.state_dir(runtime_config(ctx, runtime), ctx.home, runtime) / events.EVENTS_FILE
    entries = events.read(path)
    if not entries:
        return "0 events"
    last = entries[-1]
    when = last.get("ts")
    stamp = (
        dt.datetime.fromtimestamp(when, dt.UTC).isoformat(timespec="seconds")
        if isinstance(when, (int, float))
        else "unknown time"
    )
    return f"{len(entries)} events (last: {last.get('event', '?')} at {stamp})"


def runtime_status(ctx: Context, record: dict, runtime: str) -> list[str]:
    """Summarize one runtime's recorded targets and events.

    Args:
        ctx: The command context.
        record: The installation record.
        runtime: The runtime name.

    Returns:
        One line per recorded target (every profile), or a "not installed" line.
    """
    entries = installation.targets(record, runtime)
    if not entries:
        return [f"[{runtime}] not installed"]
    summary = event_summary(ctx, runtime)
    return [
        f"[{runtime}] {entry['profile']} ({', '.join(entry['components'])}) installed "
        f"{entry.get('installed_at', '?')}: "
        + ", ".join(f"{len(entry[section])} {section}" for section in installation.SECTIONS)
        + f"; {summary}"
        for entry in entries
    ]


def kit_source_lines(entry: dict) -> list[str]:
    """Describe the kit's source checkout, its build identity and whether the checkout moved on.

    Args:
        entry: The record's kit section; one without `dirty` or `provenance` reports unknown.

    Returns:
        One line, or none when no source is recorded.
    """
    source = entry.get("source")
    if not source:
        return []
    line = f"[kit] source {source}, {build_info.describe(entry)}"
    found = kit.behind(entry)
    if found is not None:
        line += f"; behind: repo at {found[2][:8]}"
    return [line]


def cmd_status(ctx: Context, runtimes: tuple[str, ...]) -> int:
    """Print the kit's install status, every recorded target of the given runtimes and their helpers.

    Args:
        ctx: The command context.
        runtimes: The runtimes to report.

    Returns:
        EXIT_OK.
    """
    record = installation.load(ctx.home)
    entry = installation.find(record, installation.KIT_KEY)
    if entry:
        version = ctx.toolchain.version(kit.venv_python(ctx.kit))
        python = f"{version[0]}.{version[1]}" if version else "not runnable"
        ctx.say(
            f"[kit] version {entry.get('version', 'unknown')}, hash {install.files_hash(entry)}, "
            f"{len(entry['files'])} files, python {python}, installed {entry.get('installed_at', '?')}"
        )
        ctx.say(*kit_source_lines(entry))
    else:
        ctx.say("[kit] not installed")
    for runtime in runtimes:
        ctx.say(*runtime_status(ctx, record, runtime))
    ctx.say(*helper_lines(record, runtimes))
    return EXIT_OK


def parse_setting(text: str) -> tuple[str, str, object]:
    """Parse one `--set section.key=value` argument.

    Args:
        text: The argument.

    Returns:
        (section, key, value); the value is parsed as JSON, falling back to the raw string.

    Raises:
        CliError: The argument is not `section.key=value` with a single-level key.
    """
    name, sep, raw = text.partition("=")
    section, dot, key = name.strip().partition(".")
    if not sep or not dot or not section or not key or "." in key:
        msg = f"--set expects section.key=value, got {text!r}"
        raise CliError(msg)
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    return section, key, value


def settings_schema(ctx: Context) -> dict:
    """Collect every settable section: the shipped defaults plus each adapter's config.

    Args:
        ctx: The command context.

    Returns:
        Sections mapped to their known keys and default values.
    """
    schema = read_json(config.DEFAULTS_FILE)
    for runtime in RUNTIMES:
        config.deep_merge(schema, read_json(ctx.source / "adapters" / runtime / "config.json"))
    return schema


def check_setting(schema: dict, section: str, key: str, value: object) -> None:
    """Validate one setting against the schema.

    Args:
        schema: The settings schema.
        section: The setting's section.
        key: The setting's key; new keys are allowed only in sections of objects.
        value: The parsed value.

    Raises:
        CliError: The section or key is unknown, or the value has the wrong type or is below its minimum.
    """
    known = schema.get(section)
    if not isinstance(known, dict):
        msg = f"unknown setting section {section!r}"
        raise CliError(msg)
    if key not in known and not (config.holds_objects(known) and isinstance(value, dict)):
        msg = f"unknown setting {section}.{key}; known: {', '.join(sorted(known))}"
        raise CliError(msg)
    if key in known and not config.valid_override(value, known[key]):
        msg = f"{section}.{key} expects {type(known[key]).__name__}, got {value!r}"
        raise CliError(msg)
    if config.below_minimum(section, key, value):
        msg = f"{section}.{key} must be at least {config.minimum(section, key)}, got {value!r}"
        raise CliError(msg)


def setting_updates(ctx: Context, settings: list[str]) -> dict:
    """Parse and validate every `--set` argument.

    Args:
        ctx: The command context.
        settings: The raw arguments.

    Returns:
        Sections mapped to their updated keys and values.
    """
    schema = settings_schema(ctx)
    updates: dict = {}
    for section, key, value in map(parse_setting, settings):
        check_setting(schema, section, key, value)
        updates.setdefault(section, {})[key] = value
    return updates


def apply_settings(ctx: Context, settings: list[str], *, dry_run: bool) -> None:
    """Write `--set` arguments to the user config.

    Args:
        ctx: The command context.
        settings: The raw arguments.
        dry_run: Whether to only print the update.

    Raises:
        CliError: The user config cannot be updated.
    """
    updates = setting_updates(ctx, settings)
    path = config.user_config_file(ctx.home)
    if dry_run:
        ctx.say(f"would update {path}: {json.dumps(updates)}")
        return
    try:
        config.update_user_file(path, updates)
    except (TypeError, ValueError) as exc:
        msg = f"cannot update {path}: {exc}"
        raise CliError(msg) from exc
    ctx.say(f"updated {path}")


def package_config(ctx: Context, runtime: str, overrides: dict) -> dict:
    """Build a package's config: shipped defaults, adapter config and baked overrides.

    The packager's own user config stays out.

    Args:
        ctx: The command context.
        runtime: The runtime name.
        overrides: Settings to bake in.

    Returns:
        The merged config.
    """
    merged = config.deep_merge(
        read_json(ctx.source / "content" / "defaults.json"),
        read_json(ctx.source / "adapters" / runtime / "config.json"),
    )
    return config.deep_merge(merged, overrides)


def package_runtime(
    ctx: Context,
    runtime: str,
    out: Path,
    marketplace: str | None,
    overrides: dict,
    identity: dict,
    *,
    dry_run: bool,
) -> None:
    """Render one runtime's plugin into the output directory.

    Args:
        ctx: The command context.
        runtime: The runtime name.
        out: This runtime's package output directory; the plugin and listing go below it.
        marketplace: Name of a marketplace listing to write as well, or None.
        overrides: Settings baked into the package.
        identity: The build identity recorded in the package.
        dry_run: Whether to plan and validate without writing.

    Raises:
        CliError: The runtime has no plugin, the package cannot be rendered, or it cannot be written.
    """
    try:
        module = ctx.load_plugin(runtime)
        build, listing_for = module.plugin_spec, module.marketplace
    except (ImportError, AttributeError) as exc:
        msg = f"{runtime} has no plugin package (adapters/{runtime}/plugin.py): {exc}"
        raise CliError(msg) from exc
    try:
        spec = build(package_config(ctx, runtime, overrides))
        files = package.plan(ctx.source, runtime, spec, overrides, identity=identity)
    except ValueError as exc:
        msg = f"{runtime}: cannot render the package: {exc}"
        raise CliError(msg) from exc
    listing = listing_for(marketplace, spec) if marketplace else None
    target = package.plugin_dir(out, spec)
    if dry_run:
        ctx.say(
            f"[{runtime}] would package {spec.name} {spec.manifest.get('version')} ({len(files)} files, "
            f"{build_info.describe(identity)}) at {target}",
            *([f"[{runtime}] would list it in {out / listing[0]}"] if listing else []),
        )
        return
    try:
        written = package.write(out, spec, files, listing)
    except package.PackageError as exc:
        raise CliError(str(exc)) from exc
    ctx.say(
        f"[{runtime}] packaged {spec.name} {spec.manifest.get('version')} ({len(files)} files, "
        f"{build_info.describe(identity)}) at {target}",
        *([f"[{runtime}] marketplace {written.get('name')}: {out / listing[0]}"] if written is not None else []),
    )


def packaged_runtimes(ctx: Context, runtimes: tuple[str, ...], *, every: bool) -> tuple[str, ...]:
    """Select the runtimes whose source checkout has a plugin package spec.

    Args:
        ctx: The command context.
        runtimes: The selected runtimes.
        every: Whether `--runtime all` selected them; runtimes without a plugin are then skipped
            with a note instead of failing.

    Returns:
        The runtimes with `adapters/<runtime>/plugin.py`, in selection order.

    Raises:
        CliError: An explicitly selected runtime has no plugin, or no selected runtime has one.
    """
    found = tuple(rt for rt in runtimes if (ctx.source / "adapters" / rt / "plugin.py").is_file())
    missing = [rt for rt in runtimes if rt not in found]
    if missing and not every:
        msg = f"{missing[0]} has no plugin package (adapters/{missing[0]}/plugin.py)"
        raise CliError(msg)
    ctx.say(*(f"[{rt}] skipped: no plugin package (adapters/{rt}/plugin.py)" for rt in missing))
    if not found:
        msg = "no selected runtime has a plugin package"
        raise CliError(msg)
    return found


def cmd_package(ctx: Context, runtimes: tuple[str, ...], args: argparse.Namespace) -> int:
    """Render each runtime's plugin into `<--out>/<runtime>/`, baking in `--set` values.

    Args:
        ctx: The command context.
        runtimes: The runtimes to package.
        args: The parsed arguments, for runtime, out, marketplace, settings, source_revision and dry_run.

    Returns:
        EXIT_OK.

    Raises:
        CliError: `--out` is missing, or `--source-revision` is malformed or contradicts the
            checkout's HEAD.
    """
    if args.out is None:
        msg = "package needs --out DIR"
        raise CliError(msg)
    overrides = setting_updates(ctx, args.settings)
    try:
        identity = build_info.identify(ctx.source, args.source_revision)
    except build_info.BuildInfoError as exc:
        raise CliError(str(exc)) from exc
    out = args.out.expanduser().absolute()
    for runtime in packaged_runtimes(ctx, runtimes, every="all" in args.runtime):
        package_runtime(ctx, runtime, out / runtime, args.marketplace, overrides, identity, dry_run=args.dry_run)
    if args.dry_run:
        ctx.say("Dry run: nothing was written.")
    return EXIT_OK


def update_receipt(ctx: Context) -> Path:
    """Locate the pending release receipt for the shared kit.

    Args:
        ctx: The command context.

    Returns:
        The recovery file inside the release source directory.
    """
    return ctx.kit.parent / "release-sources" / "pending.json"


def valid_pending_targets(targets: object) -> bool:
    """Tell whether a receipt's `targets` names script targets.

    Args:
        targets: The receipt's `targets` value.

    Returns:
        True for a non-empty list of `{runtime, profile}` objects with absolute profiles.
    """
    return (
        isinstance(targets, list)
        and bool(targets)
        and all(
            isinstance(item, dict)
            and set(item) == {"runtime", "profile"}
            and isinstance(item["runtime"], str)
            and isinstance(item["profile"], str)
            and Path(item["profile"]).is_absolute()
            for item in targets
        )
    )


def pending_update(ctx: Context) -> dict:
    """Read the recovery file, refusing to forget an unreadable operation.

    Args:
        ctx: The command context.

    Returns:
        The recovery data, or an empty mapping when no update is pending.

    Raises:
        CliError: The recovery file does not describe a supported update.
    """
    path = update_receipt(ctx)
    pending = read_json(path)
    source = pending.get("source")
    if not pending and not path.exists():
        return {}
    if (
        not isinstance(source, str)
        or Path(source).resolve().parent != path.parent.resolve()
        or not valid_pending_targets(pending.get("targets"))
        or not isinstance(pending.get("commit"), str)
        or not kit.COMMIT.fullmatch(pending["commit"])
    ):
        msg = f"cannot read the pending release update at {path}"
        raise CliError(msg)
    return pending


def pending_targets(ctx: Context, pending: dict, record: dict) -> list[Target]:
    """Select the recorded targets a resumed release update reinstalls.

    Targets removed since the update started are skipped.

    Args:
        ctx: The command context.
        pending: The validated recovery data.
        record: The installation record, loaded under the home lock.

    Returns:
        The recorded targets the receipt lists.

    Raises:
        CliError: A target was installed after the update started, so the receipt does not cover it.
    """
    wanted = {(item["runtime"], item["profile"]) for item in pending["targets"]}
    current = recorded_targets(record)
    added = [target for target in current if (target.runtime, str(target.profile)) not in wanted]
    if added:
        names = ", ".join(f"{target.runtime} ({target.profile})" for target in added)
        msg = (
            f"{names} was installed after this release update started; uninstall it and rerun update --apply, "
            f"or remove {update_receipt(ctx)} to start the update again"
        )
        raise CliError(msg)
    return current


def apply_staged_update(ctx: Context) -> int:
    """Apply the pending release to every target it recorded, under the home lock.

    Args:
        ctx: The staged installer's command context; the caller holds the home lock.

    Returns:
        The installer exit code, or success if every recorded target was removed meanwhile.

    Raises:
        CliError: The staged checkout or installed version changed, or targets were added.
    """
    pending = pending_update(ctx)
    commit = pending.get("commit")
    if (
        pending.get("source") != str(ctx.source.resolve())
        or kit.source_commit(ctx.source) != commit
        or build_info.inputs_dirty(ctx.source) is not False
    ):
        msg = "the staged release checkout no longer matches the pending update"
        raise CliError(msg)
    record = installation.load(ctx.home)
    targets = pending_targets(ctx, pending, record)
    if not targets:
        ctx.say("The recorded script targets have been removed.")
        return EXIT_OK
    installed = record.get(installation.KIT) or {}
    current = releases.version_tuple(installed.get("version"))
    target = releases.version_tuple(kit.source_version(ctx.source))
    if current > target or (current == target and installed.get("commit") != commit):
        msg = "the installed kit has changed since this release update started"
        raise CliError(msg)
    return reinstall_recorded(ctx, record, targets, require_clean=True)


def run_pending_update(ctx: Context, pending: dict) -> int:
    """Run the staged installer and retire the receipt once it succeeds.

    Args:
        ctx: The command context.
        pending: The validated recovery data.

    Returns:
        The installer exit code.

    Raises:
        CliError: The staged checkout changed or its installer timed out.
    """
    source = Path(pending["source"])
    if kit.source_commit(source) != pending["commit"] or build_info.inputs_dirty(source) is not False:
        msg = "the staged release checkout no longer matches the pending update"
        raise CliError(msg)
    python = kit.venv_python(ctx.kit)
    if not python.is_file():
        python = ctx.toolchain.find_python()
    argv = [str(python), str(source / "cli.py"), "install", "--release-update", "--home", str(ctx.home)]
    try:
        result = subprocess.run(argv, timeout=kit.TOOL_SECONDS, check=False)  # noqa: S603
    except subprocess.TimeoutExpired as exc:
        msg = "release installer timed out; run update --apply to resume it"
        raise CliError(msg) from exc
    if result.returncode == EXIT_OK:
        update_receipt(ctx).unlink()
    return result.returncode


def stage_update(ctx: Context, record: dict, release: releases.Release) -> int:
    """Stage a published release and record every script target before applying.

    Args:
        ctx: The command context.
        record: The installation record.
        release: The newer stable release.

    Returns:
        The installer exit code.

    Raises:
        CliError: Nothing is script-installed.
        OSError: The staged release could not be recorded.
        ReleaseError: The release could not be staged or verified.
    """
    targets = [{"runtime": target.runtime, "profile": str(target.profile)} for target in recorded_targets(record)]
    if not targets:
        msg = "nothing is script-installed in this home"
        raise CliError(msg)
    path = update_receipt(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    source = Path(tempfile.mkdtemp(prefix=f"{release.tag}-", dir=path.parent)).resolve()
    try:
        releases.stage(release, source)
        pending = {"source": str(source), "commit": kit.source_commit(source), "targets": targets}
        write_json(path, pending)
    except OSError, releases.ReleaseError:
        shutil.rmtree(source)
        raise
    return run_pending_update(ctx, pending)


def from_recorded_source(ctx: Context, entry: dict) -> bool:
    """Tell whether this run comes from the kit's recorded source checkout.

    A source checkout updates from itself, never from published releases.

    Args:
        ctx: The command context.
        entry: The record's kit section, empty when the kit is not installed.

    Returns:
        True when the context's source resolves to the recorded source.
    """
    source = entry.get("source")
    return isinstance(source, str) and Path(source).resolve() == ctx.source.resolve()


def update_apply(ctx: Context) -> int:
    """Resume a pending release, reinstall from the recorded source checkout, or install a newer release.

    Every path reinstalls every recorded target with its recorded profile and components. Only a
    run from outside the recorded source checkout looks up published releases.

    Args:
        ctx: The command context.

    Returns:
        The installer exit code.
    """
    with file_lock(update_receipt(ctx).parent / "update.lock"):
        pending = pending_update(ctx)
        if pending:
            return run_pending_update(ctx, pending)
        with directory_lock(ctx.home):
            record = installation.load(ctx.home)
            entry = record.get(installation.KIT) or {}
            if from_recorded_source(ctx, entry):
                return reinstall_recorded(ctx, record, recorded_targets(record), require_clean=False)
        release = releases.available(entry)
        if release:
            return stage_update(ctx, record, release)
    ctx.say("No newer stable Context Guard release is available.")
    return EXIT_OK


def update_check(ctx: Context) -> int:
    """Report a pending update, a moved source checkout or a newer published release.

    A run from the recorded source checkout does not look up releases.

    Args:
        ctx: The command context.

    Returns:
        EXIT_OK.
    """
    pending = pending_update(ctx)
    if pending:
        names = ", ".join(f"{item['runtime']} ({item['profile']})" for item in pending["targets"])
        ctx.say(f"Context Guard update pending for {names}. Run update --apply to resume it.")
        return EXIT_OK
    entry = installation.load(ctx.home).get(installation.KIT) or {}
    moved = kit.behind(entry)
    if moved is not None:
        source, recorded, current = moved
        ctx.say(
            f"The kit source {source} moved from {recorded[:8]} to {current[:8]}. "
            f"Run `{kit.update_command(ctx.home, source)}` to update."
        )
        return EXIT_OK
    if from_recorded_source(ctx, entry):
        ctx.say(f"Context Guard is up to date with its source checkout {entry['source']}.")
        return EXIT_OK
    release = releases.available(entry)
    if release:
        ctx.say(f"Context Guard {release.tag} is available. Run update --apply to install it.")
        return EXIT_OK
    ctx.say("No newer stable Context Guard release is available.")
    return EXIT_OK


def mutate_installation(
    ctx: Context, runtimes: tuple[str, ...], components: tuple[str, ...], args: argparse.Namespace
) -> int:
    """Serialize installer changes without writing during a preview.

    Args:
        ctx: The command context.
        runtimes: The selected runtimes.
        components: The selected components.
        args: The installer's parsed arguments.

    Returns:
        The install or uninstall exit code.
    """
    command = cmd_install if args.command == "install" else cmd_uninstall
    if args.dry_run:
        return command(ctx, runtimes, components, dry_run=True, force=args.force)
    ctx.home.mkdir(parents=True, exist_ok=True)
    with directory_lock(ctx.home):
        if args.release_update:
            return apply_staged_update(ctx)
        return command(ctx, runtimes, components, dry_run=False, force=args.force)


def check_flags(args: argparse.Namespace) -> None:
    """Reject flags the selected command does not support.

    Args:
        args: The parsed arguments.

    Raises:
        CliError: A supplied flag does not apply to the command.
    """
    if args.release_update and (
        args.command != "install" or args.dry_run or args.force or args.settings or args.runtime or args.component
    ):
        msg = "invalid flags for staged release installation"
        raise CliError(msg)
    if args.command == "update" and (
        args.runtime
        or args.component
        or args.force
        or args.settings
        or args.out
        or args.marketplace
        or args.source_revision
    ):
        msg = "update accepts --home, --apply and --dry-run"
        raise CliError(msg)
    if args.apply and args.command != "update":
        msg = "--apply is only supported by update"
        raise CliError(msg)
    if args.component and args.command not in {"install", "uninstall"}:
        msg = "--component is only supported by install and uninstall"
        raise CliError(msg)


def dispatch(ctx: Context, runtimes: tuple[str, ...], args: argparse.Namespace) -> int:
    """Run the requested command with its supported settings and flags.

    Args:
        ctx: The command context.
        runtimes: The selected runtimes.
        args: The parsed arguments.

    Returns:
        The command's exit code.
    """
    check_flags(args)
    if args.command == "update":
        return update_apply(ctx) if args.apply and not args.dry_run else update_check(ctx)
    if args.command == "package":
        return cmd_package(ctx, runtimes, args)
    if args.settings:
        apply_settings(ctx, args.settings, dry_run=args.dry_run)
    if args.command in {"install", "uninstall"}:
        return mutate_installation(ctx, runtimes, tuple(dict.fromkeys(args.component)) or COMPONENTS, args)
    if args.command == "doctor":
        return cmd_doctor(ctx, runtimes)
    return cmd_status(ctx, runtimes)


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    result = argparse.ArgumentParser(prog="context-guard", description=__doc__.splitlines()[0])
    result.add_argument("command", choices=COMMANDS)
    result.add_argument(
        "--runtime",
        default=[],
        action="append",
        choices=(*RUNTIMES, "all"),
        help="repeatable; all selects every runtime",
    )
    result.add_argument(
        "--component",
        default=[],
        action="append",
        choices=COMPONENTS,
        help="install/uninstall: repeatable; defaults to every component",
    )
    result.add_argument("--home", type=Path, default=Path.home(), help="home directory to install into")
    result.add_argument("--release-update", action="store_true", help=argparse.SUPPRESS)
    result.add_argument(
        "--apply", action="store_true", help="update: reinstall every recorded target from the newer source"
    )
    result.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    result.add_argument("--force", action="store_true", help="replace conflicting files, keeping backups")
    result.add_argument(
        "--set",
        dest="settings",
        action="append",
        default=[],
        metavar="SECTION.KEY=VALUE",
        help="write a setting to <home>/.context-guard/config.json (repeatable); "
        "with package, bake it into the package instead",
    )
    result.add_argument("--out", type=Path, help="package: directory to render <DIR>/<runtime>/ plugins into")
    result.add_argument("--marketplace", metavar="NAME", help="package: also write a marketplace listing")
    result.add_argument(
        "--source-revision",
        metavar="SHA",
        help="package: full commit hash of a source tree without git metadata; in a git checkout it must equal HEAD",
    )
    return result


def main(
    argv: list[str] | None = None,
    *,
    toolchain: kit.Toolchain | None = None,
    load_mapping: Callable[[str], ModuleType] = import_mapping,
    source: Path = ROOT,
    out: TextIO | None = None,
) -> int:
    """Run the CLI; expected failures print one stderr line and exit with EXIT_ERROR.

    Args:
        argv: The arguments without the program name, or None for `sys.argv`.
        toolchain: Interpreter discovery and venv creation, or None for the real toolchain.
        load_mapping: Import a runtime's adapter mapping.
        source: The source checkout to install or package from.
        out: Where user-facing lines are printed, or None for stdout.

    Returns:
        EXIT_OK, EXIT_ISSUES or EXIT_ERROR.
    """
    arguments = parser()
    args = arguments.parse_args(argv)
    if args.command != "update" and not args.runtime and not args.release_update:
        arguments.error("the following arguments are required: --runtime")
    ctx = Context(
        args.home.expanduser().absolute(), source, toolchain or kit.Toolchain(), load_mapping, out or sys.stdout
    )
    runtimes = RUNTIMES if "all" in args.runtime else tuple(dict.fromkeys(args.runtime))
    try:
        return dispatch(ctx, runtimes, args)
    except (CliError, installation.RecordError, kit.ToolchainError, releases.ReleaseError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
