#!/usr/bin/env python3
"""context-guard install|uninstall|doctor|status|package|update|config|brief for every supported runtime.

Exit codes: 0 success, 1 conflicts were skipped or doctor found problems, 2 the command
could not run (bad arguments, missing adapter mapping, unreadable installation record, no usable
interpreter, I/O error). Mutating and reporting commands read the installation record once
(`core.installation`); an unreadable record is reported with its path and never overwritten.
Hook trust is never written: review new hooks through each runtime's own controls.
`package` renders a self-contained plugin into <--out>/<runtime> instead of installing into a
home; its --set values are baked into the package rather than written to the user config.
`config list|get|set|unset` inspects and edits the user config (`<home>/.context-guard/config.json`);
installation bookkeeping lives in the installation record and is never part of it.
`brief create|find|show|rename|move` works with the BRIEF store and has its own arguments
(`core.brief_command`).
"""

import argparse
import datetime as dt
import importlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import TextIO

from adapters.registry import discover
from core import (
    brief_command,
    briefs,
    build_info,
    config,
    events,
    install,
    installation,
    instructions,
    kit,
    package,
    releases,
    settings,
)
from core.features import Feature
from core.install_spec import InstallSpec
from core.state import directory_lock, file_lock, read_json, write_json

ROOT = Path(__file__).resolve().parent
RUNTIMES = tuple(discover())
COMMANDS = ("install", "uninstall", "doctor", "status", "package", "update", "config")
BRIEF_COMMAND = "brief"
CONFIG_OPERANDS = {"list": 0, "get": 1, "set": 2, "unset": 1}
COMPONENTS = (installation.ORCHESTRATION, installation.ENGINEERING)
RECOVERY_HINT = (
    "If an install or update was interrupted, rerun `install` (or `update --apply`) to complete the "
    "interrupted operation, or edit or remove the kept files by hand and rerun."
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


def registers_hooks(runtime: str) -> bool:
    """Tell whether a runtime's adapter registers hooks, which have trust and an event log.

    Args:
        runtime: The runtime name.

    Returns:
        False for an adapter that installs only native instructions and skills.
    """
    return discover()[runtime].hooks is not None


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


def target_key(runtime: str, profile: Path, component: str) -> tuple:
    """Build the installation record key of a script target.

    Args:
        runtime: The runtime name.
        profile: The resolved runtime profile directory.
        component: The component installed into the profile.

    Returns:
        The target's record key.
    """
    identity = {"runtime": runtime, "profile": str(profile), "component": component}
    return installation.entry_key(installation.TARGETS, identity)


@dataclass(frozen=True)
class Target:
    """One script target: one component installed into a runtime profile.

    Attributes:
        runtime: The runtime name.
        profile: The resolved runtime profile directory everything is rendered into.
        component: The component, one of COMPONENTS.
    """

    runtime: str
    profile: Path
    component: str

    @property
    def key(self) -> tuple:
        """The target's installation record key."""
        return target_key(self.runtime, self.profile, self.component)


def recorded_targets(record: dict) -> list[Target]:
    """List every script target the record holds, with its recorded profile and component.

    Args:
        record: The installation record.

    Returns:
        The targets, in record order.
    """
    return [
        Target(entry["runtime"], Path(entry["profile"]), entry["component"]) for entry in installation.targets(record)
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


def brief_store(ctx: Context, runtime: str) -> Path:
    """Locate the BRIEF store one runtime is configured to use.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The BRIEF directory.
    """
    return config.brief_dir(runtime_config(ctx, runtime), ctx.home)


def brief_stores(ctx: Context, runtimes: tuple[str, ...]) -> list[Path]:
    """Locate the shared BRIEF store and those of the given runtimes.

    Args:
        ctx: The command context.
        runtimes: The runtime names.

    Returns:
        Each configured directory once, first the one the `brief` command uses without a runtime.
    """
    shared = config.load_config(config.sources_for("", ctx.home, None))
    return list(dict.fromkeys([config.brief_dir(shared, ctx.home), *(brief_store(ctx, name) for name in runtimes)]))


def create_stores(ctx: Context, targets: list[Target]) -> None:
    """Create the BRIEF store of every orchestration target that is given access to it.

    A grant to a missing directory is unusable in some runtimes.

    Args:
        ctx: The command context.
        targets: The targets being installed.
    """
    for target in targets:
        if target.component != installation.ORCHESTRATION or Feature.BRIEF_ACCESS in discover()[target.runtime].gaps:
            continue
        if runtime_config(ctx, target.runtime)["brief_access"]["enabled"]:
            briefs.ensure_directory(brief_store(ctx, target.runtime))


def runtime_spec(ctx: Context, runtime: str, profile: Path, component: str) -> InstallSpec:
    """Render one component's install spec for a runtime profile through the adapter mapping.

    Orchestration renders `install_spec` (hooks, policy, skills); engineering renders
    `engineering_spec` (the instruction entry that references the kit's engineering foundations, and the
    engineering skills).

    Args:
        ctx: The command context.
        runtime: The runtime name.
        profile: The profile directory to render into; the environment is not consulted.
        component: The component, one of COMPONENTS.

    Returns:
        The spec, which targets the kit and its venv python.

    Raises:
        CliError: The mapping is unavailable, cannot render, or returns another runtime's spec.
    """
    mapping = runtime_mapping(ctx, runtime)
    try:
        build = mapping.engineering_spec if component == installation.ENGINEERING else mapping.install_spec
    except AttributeError as exc:
        msg = f"adapters/{runtime}/mapping.py is unavailable: {exc}"
        raise CliError(msg) from exc
    try:
        if component == installation.ENGINEERING:
            spec = build(ctx.kit, profile)
        else:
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


def require_own_kit(ctx: Context) -> None:
    """Refuse to change an install whose kit is reached through a symlink that leads elsewhere.

    Its venv and hook commands would go through the link too, so no part of the command can proceed.

    Args:
        ctx: The command context.

    Raises:
        CliError: A symlink at the kit or its venv leads nowhere, or out of the home and context-guard's directory.
    """
    roots = (ctx.home.resolve(), config.kit_root(ctx.home).resolve())
    problem = install.link_problem(kit.venv_dir(ctx.kit), roots)
    if problem is not None:
        raise CliError(problem)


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


def kit_install(ctx: Context, record: dict) -> install.Plan:
    """Plan the kit install.

    Args:
        ctx: The command context.
        record: The installation record as loaded.

    Returns:
        The plan.
    """
    extra = {"source": str(ctx.source), **build_info.identify(ctx.source)}
    return install.plan(kit_spec(ctx), record, installation.KIT_KEY, ctx.home, extra=extra)


def target_install(ctx: Context, record: dict, target: Target) -> list[Callable[[dict], install.Plan]]:
    """Build the planners of one target's install.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        target: The target to install.

    Returns:
        A function planning the install against a given installation record and, when the record holds a
        plugin helper the target retires, one planning that helper's removal.
    """
    spec = runtime_spec(ctx, target.runtime, target.profile, target.component)
    adopt = None
    if target.component == installation.ORCHESTRATION:
        adopt = install.helper_key(instructions.helper_name(target.runtime), target.runtime, target.profile)
    planners = [lambda current: install.plan(spec, current, target.key, ctx.home, adopt=adopt)]
    retired = install.retired_key(spec, record, target.runtime, target.profile)
    if retired is not None:
        planners.append(
            lambda current: install.plan_uninstall(
                spec.retired_helper, current, retired, ctx.home, after=planners[0](current)
            )
        )
    return planners


def apply_in_turn(
    ctx: Context, planners: list[Callable[[dict], install.Plan | None]], reported: list[install.Plan]
) -> bool:
    """Plan each target against the record and files the previous targets left, then apply it.

    Targets of one run can change the same file (both Claude Code components grant permissions in
    `settings.json`), so a plan made before an earlier target was applied would overwrite its change.
    A file edited after the report can make a fresh plan keep it; such conflicts are reported here.

    Args:
        ctx: The command context; the caller holds the home lock.
        planners: One planner per target, in application order; a planner returning None is skipped.
        reported: The plans already reported to the user.

    Returns:
        Whether any applied plan skipped a conflict.
    """
    shown = {plan.key: plan.conflicts for plan in reported}
    conflicts = False
    for build in planners:
        plan = build(installation.load(ctx.home))
        if plan is None:
            continue
        if plan.conflicts and plan.conflicts != shown.get(plan.key):
            ctx.say(*(f"[{plan.runtime}] conflict: {c.path}: {c.message}" for c in plan.conflicts))
        conflicts = conflicts or bool(plan.conflicts)
        install.apply(plan, ctx.home)
    return conflicts


def install_targets(ctx: Context, record: dict, targets: list[Target], *, dry_run: bool, require_clean: bool) -> int:
    """Install the kit, its venv and the given targets.

    Args:
        ctx: The command context.
        record: The installation record as loaded, under the home lock unless this is a dry run.
        targets: The targets to install.
        dry_run: Whether to only print the plan.
        require_clean: Whether any conflict prevents all writes.

    Returns:
        EXIT_ISSUES when conflicts were skipped, otherwise EXIT_OK.

    Raises:
        CliError: A recorded target's runtime is unknown to this installer, so replacing the shared
            kit would remove the hook code that target still runs.
    """
    require_own_kit(ctx)
    unknown = sorted({target.runtime for target in recorded_targets(record)} - set(RUNTIMES))
    if unknown:
        msg = (
            f"this version does not support the installed {', '.join(unknown)} target(s); "
            "uninstall them first with the version that installed them"
        )
        raise CliError(msg)
    planners = [build for target in targets for build in target_install(ctx, record, target)]
    plans = [kit_install(ctx, record), *(build(record) for build in planners)]
    conflicts = report(ctx, plans, dry_run=dry_run)
    if require_clean and conflicts:
        return EXIT_ISSUES
    base = kit.venv_base(ctx.kit, ctx.toolchain)
    if dry_run:
        venv = f"would create {kit.venv_dir(ctx.kit)} from {base}" if base else "kit venv is usable"
        ctx.say(f"[kit] {venv}", "Dry run: nothing was written.")
        return EXIT_ISSUES if conflicts else EXIT_OK
    install.apply(plans[0], ctx.home)
    python = kit.create_kit_venv(ctx.kit, base, ctx.toolchain) if base else kit.venv_python(ctx.kit)
    create_stores(ctx, targets)
    conflicts = apply_in_turn(ctx, planners, plans) or conflicts
    names = ", ".join(dict.fromkeys(target.runtime for target in targets))
    if any(target.component == installation.ORCHESTRATION and registers_hooks(target.runtime) for target in targets):
        ctx.say(
            f"[kit] hooks run {python}",
            f"Installed {names}. Start a new session to load the hooks; hook trust is unchanged, "
            "review new hooks in each runtime.",
        )
    else:
        ctx.say(f"Installed {names}. Start a new session to load the instructions.")
    if conflicts:
        ctx.say("Some files were skipped because of conflicts (see above).")
    return EXIT_ISSUES if conflicts else EXIT_OK


def cmd_install(ctx: Context, runtimes: tuple[str, ...], components: tuple[str, ...], *, dry_run: bool) -> int:
    """Install the kit and the given components into each runtime's selected profile.

    Each component is its own target; components already installed and not requested are left alone.

    Args:
        ctx: The command context.
        runtimes: The runtimes to install.
        components: The components to install.
        dry_run: Whether to only print the plan.

    Returns:
        EXIT_ISSUES when conflicts were skipped, otherwise EXIT_OK.
    """
    record = installation.load(ctx.home)
    targets = []
    for runtime in runtimes:
        profile = selected_profile(ctx, runtime)
        targets += [Target(runtime, profile, name) for name in COMPONENTS if name in components]
    return install_targets(ctx, record, targets, dry_run=dry_run, require_clean=False)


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
        CliError: Nothing is script-installed in this home.
    """
    if not targets:
        msg = "nothing is script-installed in this home"
        raise CliError(msg)
    return install_targets(ctx, record, targets, dry_run=False, require_clean=require_clean)


def kit_removal(ctx: Context, record: dict) -> install.Plan | None:
    """Plan removal of the kit, its venv, its bytecode caches and, once the kit entry goes, its update residue.

    The residue is the background update's log and its lock, and the release staging directory.

    Args:
        ctx: The command context.
        record: The installation record as loaded.

    Returns:
        The plan, or None when the kit is not installed.
    """
    if installation.find(record, installation.KIT_KEY) is None:
        return None
    plan = install.plan_uninstall(InstallSpec(kit.KIT_RUNTIME), record, installation.KIT_KEY, ctx.home)
    venv = kit.venv_dir(ctx.kit)
    if venv.exists() or venv.is_symlink():
        plan.changes.append(install.Change(install.REMOVE_TREE, venv, reason="venv"))
    plan.changes += [
        install.Change(install.REMOVE_TREE, cache, reason="bytecode") for cache in kit.bytecode_dirs(ctx.kit)
    ]
    if plan.entry is None:
        log = kit.update_log(ctx.home)
        plan.changes += [
            install.Change(install.REMOVE, path, reason="update log")
            for path in (log, log.with_name(log.name + ".lock"))
            if path.is_file()
        ]
        staging = update_receipt(ctx).parent
        if staging.is_dir() and not staging.is_symlink():
            plan.changes.append(install.Change(install.REMOVE_TREE, staging, reason="update staging"))
    return plan


def overlap(one: Path, other: Path) -> bool:
    """Tell whether two paths are the same or one contains the other.

    Args:
        one: A path.
        other: Another path.

    Returns:
        Whether they overlap.
    """
    return one.is_relative_to(other) or other.is_relative_to(one)


def retire_state(ctx: Context, record: dict, entry: dict, plan: install.Plan) -> None:
    """Add the removal of a runtime's session state to its uninstall plan once nothing may need it.

    The state goes only when the plan removes an orchestration target completely, no other profile of
    the runtime keeps orchestration, no plugin helper of the runtime is recorded, and the state is a
    real directory inside the context-guard directory that neither holds nor lies in a configured BRIEF
    store or the handoff directory of earlier versions and holds no Markdown file, which is the user's.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        entry: The target's record entry before this run.
        plan: The target's uninstall plan; changed in place.
    """
    runtime, orchestration = entry["runtime"], installation.ORCHESTRATION
    if entry["component"] != orchestration or plan.entry is not None:
        return
    others = [item for item in installation.targets(record, runtime) if item["profile"] != entry["profile"]]
    if any(item["component"] == orchestration for item in others) or any(
        item["runtime"] == runtime for item in record[installation.HELPERS]
    ):
        return
    state = config.state_dir(runtime_config(ctx, runtime), ctx.home, runtime)
    real = state.resolve()
    if state.is_symlink() or not state.is_dir() or config.kit_root(ctx.home).resolve() not in real.parents:
        return
    stores = [config.retired_store(ctx.home), *brief_stores(ctx, RUNTIMES)]
    if any(overlap(state, store) or overlap(real, store.resolve()) for store in stores) or any(real.rglob("*.md")):
        return
    plan.changes.append(install.Change(install.REMOVE_TREE, state, reason="session state"))
    plan.prune.append(str(state.parent))


def retire_store(ctx: Context, record: dict, entry: dict, plan: install.Plan) -> None:
    """Let an uninstall plan remove an empty BRIEF store that no other install uses.

    A store whose real place is outside the context-guard directory is one the user chose, and stays; so does a
    link, which pruning never removes.

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        entry: The target's record entry before this run.
        plan: The target's uninstall plan; changed in place.
    """
    orchestration = installation.ORCHESTRATION
    if entry["component"] != orchestration or plan.entry is not None:
        return
    store = brief_store(ctx, entry["runtime"])
    real = store.resolve()
    if config.kit_root(ctx.home).resolve() not in real.parents:
        return
    others = [item for item in installation.targets(record) if item["component"] == orchestration and item != entry]
    if all(brief_store(ctx, item["runtime"]).resolve() != real for item in (*others, *record[installation.HELPERS])):
        plan.prune.append(str(store))


def target_uninstall(ctx: Context, target: Target) -> Callable[[dict], install.Plan]:
    """Build the planner of one target's removal, with the session state and empty BRIEF store it used last.

    Args:
        ctx: The command context.
        target: The installed target to remove.

    Returns:
        A function planning the removal against a given installation record.
    """
    spec = runtime_spec(ctx, target.runtime, target.profile, target.component)

    def build(record: dict) -> install.Plan:
        plan = install.plan_uninstall(spec, record, target.key, ctx.home)
        entry = installation.find(record, target.key)
        if entry is not None:
            retire_state(ctx, record, entry, plan)
            retire_store(ctx, record, entry, plan)
        return plan

    return build


def uninstall_plans(
    ctx: Context, record: dict, runtimes: tuple[str, ...], components: tuple[str, ...]
) -> tuple[list[install.Plan], list[Callable[[dict], install.Plan | None]]]:
    """Plan removing components from each runtime's selected profile, and the kit once no target is left.

    Each installed component's target is reversed on its own. Plugin helpers never keep the kit.
    A runtime's session state goes with its last orchestration (`retire_state`).

    Args:
        ctx: The command context.
        record: The installation record as loaded.
        runtimes: The runtimes to uninstall from; ones with none of the components installed are reported.
        components: The components to remove.

    Returns:
        One plan per installed target, then the kit plan when the kit goes too; and the planners
        that rebuild those plans in the same order for `apply_in_turn`.
    """
    require_own_kit(ctx)
    planners = []
    for runtime in runtimes:
        profile = selected_profile(ctx, runtime)
        targets = [Target(runtime, profile, name) for name in COMPONENTS if name in components]
        found = [target for target in targets if installation.find(record, target.key)]
        if not found:
            ctx.say(f"[{runtime}] {', '.join(components)} not installed in {profile}")
        planners += [target_uninstall(ctx, target) for target in found]
    plans = [build(record) for build in planners]
    removed = {plan.key for plan in plans if plan.entry is None}
    remaining = [target for target in recorded_targets(record) if target.key not in removed]
    kit_plan = None if remaining else kit_removal(ctx, record)
    if kit_plan is None:
        return plans, planners
    return [*plans, kit_plan], [*planners, lambda current: None if installation.targets(current) else kit_plan]


def cmd_uninstall(ctx: Context, runtimes: tuple[str, ...], components: tuple[str, ...], *, dry_run: bool) -> int:
    """Remove components from the given runtimes, and the kit once no script target is left.

    Args:
        ctx: The command context.
        runtimes: The runtimes to uninstall from.
        components: The components to remove.
        dry_run: Whether to only print the plan.

    Returns:
        EXIT_ISSUES when edited files were kept, otherwise EXIT_OK.
    """
    plans, planners = uninstall_plans(ctx, installation.load(ctx.home), runtimes, components)
    conflicts = report(ctx, plans, dry_run=dry_run)
    if dry_run:
        ctx.say("Dry run: nothing was changed.")
        return EXIT_ISSUES if conflicts else EXIT_OK
    conflicts = apply_in_turn(ctx, planners, plans) or conflicts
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


def store_problems(ctx: Context, runtimes: tuple[str, ...]) -> list[str]:
    """Report BRIEF stores, the shared one included, that users other than their owner can access.

    Args:
        ctx: The command context.
        runtimes: The runtimes whose configured stores are checked too.

    Returns:
        One message per such store, with the command that makes it private.
    """
    return [
        f"other users can access {store}; make it private with: {shlex.join(['chmod', '700', str(store)])}"
        for store in brief_stores(ctx, runtimes)
        if store.is_dir() and store.stat().st_mode & briefs.OTHERS
    ]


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
    """Report drift between the rendered install and the home, and BRIEF stores others can access.

    Args:
        ctx: The command context.
        runtimes: The runtimes whose recorded targets (in every profile) and BRIEF stores are checked.

    Returns:
        EXIT_ISSUES when none is installed or any problem was found, otherwise EXIT_OK.
    """
    record = installation.load(ctx.home)
    found = {kit.KIT_RUNTIME: kit_problems(ctx, record), "briefs": store_problems(ctx, runtimes)}
    installed = [target for target in recorded_targets(record) if target.runtime in runtimes]
    ctx.say(*(f"[{rt}] not installed" for rt in runtimes if all(t.runtime != rt for t in installed)))
    for target in installed:
        spec = runtime_spec(ctx, target.runtime, target.profile, target.component)
        problems = install.doctor(spec, record, target.key, ctx.kit, kit.venv_python(ctx.kit))
        label = f"{target.runtime} {target.component} {target.profile}"
        found[label] = problems
        ctx.say(*(f"[{label}] note: {note}" for note in install.edit_notes(spec)))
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
    summary = f"; {event_summary(ctx, runtime)}" if registers_hooks(runtime) else ""
    return [
        f"[{runtime}] {entry['profile']} ({entry['component']}) installed "
        f"{entry.get('installed_at', '?')}: "
        + ", ".join(f"{len(entry[section])} {section}" for section in installation.SECTIONS)
        + summary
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


def settings_schema(ctx: Context, runtimes: tuple[str, ...] = RUNTIMES) -> dict:
    """Collect the known settings: the shipped defaults plus the given runtimes' adapter configs.

    Args:
        ctx: The command context.
        runtimes: The runtimes whose adapter config contributes settings.

    Returns:
        Sections mapped to their known keys and default values.
    """
    return settings.build_schema(ctx.source / "adapters" / runtime / "config.json" for runtime in runtimes)


def package_overrides(ctx: Context, assignments: list[str]) -> dict:
    """Parse and validate every `package --set section.key=value` argument.

    Args:
        ctx: The command context.
        assignments: The raw arguments.

    Returns:
        Sections mapped to their updated keys and values.

    Raises:
        CliError: An argument is not `name=value` or names an invalid setting.
    """
    schema = settings_schema(ctx)
    overrides: dict = {}
    for text in assignments:
        name, sep, raw = text.partition("=")
        if not sep:
            msg = f"--set expects section.key=value, got {text!r}"
            raise CliError(msg)
        try:
            path, value = settings.split_path(name), settings.parse_value(raw)
            settings.check_setting(schema, path, value)
        except settings.SettingError as exc:
            raise CliError(str(exc)) from exc
        config.deep_merge(overrides, settings.nested(path, value))
    return overrides


def config_request(args: argparse.Namespace) -> tuple[str, list[str], str | None]:
    """Validate a `config` invocation's action, operands and runtime selection.

    Args:
        args: The parsed arguments, for operands, runtime and show_origin.

    Returns:
        The action, its operands and the selected runtime (None for the shared scope of set and unset).

    Raises:
        CliError: The action or operand count is wrong, a flag does not apply to it, or `--runtime` does not
            name exactly one runtime where one is needed (list and get) or at most one (set and unset).
    """
    action, *operands = args.operands or [""]
    wanted = CONFIG_OPERANDS.get(action)
    if wanted is None or len(operands) != wanted:
        msg = "config expects: list | get NAME | set NAME VALUE | unset NAME"
        raise CliError(msg)
    if args.show_origin and action != "get":
        msg = "--show-origin is only supported by config get"
        raise CliError(msg)
    if len(args.runtime) > 1 or "all" in args.runtime or (not args.runtime and action in {"list", "get"}):
        msg = f"config {action} needs {'at most ' if action in {'set', 'unset'} else ''}one --runtime (not all)"
        raise CliError(msg)
    return action, operands, (args.runtime or [None])[0]


def runtime_settings(ctx: Context, runtime: str) -> dict[str, config.Setting]:
    """Load one runtime's effective settings with their origins.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        Dotted setting name to setting, from the process environment and the home's user config.
    """
    sources = config.sources_for(runtime, ctx.home, ctx.source / "adapters" / runtime / "config.json")
    if config.read_user_file(sources.user)[1]:
        print(f"context-guard: warning: {sources.user} is not a readable JSON object; ignored", file=sys.stderr)
    return config.effective_settings(sources)


def config_get(ctx: Context, runtime: str, name: str, *, show_origin: bool) -> None:
    """Print one effective setting.

    Args:
        ctx: The command context.
        runtime: The runtime the value is effective for.
        name: The dotted setting name.
        show_origin: Whether to append the layer that supplied the value.

    Raises:
        CliError: The name is unknown or a section.
    """
    found = runtime_settings(ctx, runtime)
    if name not in found:
        inside = sorted(key for key in found if key.startswith(f"{name}."))
        msg = (
            f"{name} is a section; settings: {', '.join(inside)}"
            if inside
            else f"unknown setting {name}; `config list --runtime {runtime}` shows every setting"
        )
        raise CliError(msg)
    text = settings.render_value(found[name].value, bare=True)
    ctx.say(f"{text}  # {found[name].origin}" if show_origin else text)


def config_path(name: str, *, min_parts: int = settings.MIN_PARTS) -> tuple[str, ...]:
    """Parse a dotted setting name.

    Args:
        name: The dotted setting name.
        min_parts: The fewest parts accepted.

    Returns:
        Its parts.

    Raises:
        CliError: The name is malformed.
    """
    try:
        return settings.split_path(name, min_parts=min_parts)
    except settings.SettingError as exc:
        raise CliError(str(exc)) from exc


def scoped_keys(runtime: str | None, path: tuple[str, ...]) -> tuple[str, ...]:
    """Locate a setting in the user file: the runtime's section, or the shared top level.

    Args:
        runtime: The runtime whose `runtimes.<runtime>` section holds the setting, or None for the top level.
        path: The setting's dotted parts.

    Returns:
        The key path from the top of the user file.
    """
    return (config.RUNTIMES_KEY, runtime, *path) if runtime else path


def config_set(ctx: Context, runtime: str | None, name: str, raw: str) -> None:
    """Validate a setting and write it to the user file.

    Args:
        ctx: The command context.
        runtime: The runtime to scope the setting to, or None to apply it to every runtime.
        name: The dotted setting name.
        raw: The value text.

    Raises:
        CliError: The setting is invalid for the scope or the user file cannot be updated.
    """
    path = config_path(name)
    keys = scoped_keys(runtime, path)
    value = settings.parse_value(raw)
    try:
        settings.check_setting(settings_schema(ctx, (runtime,) if runtime else RUNTIMES), path, value)
    except settings.SettingError as exc:
        raise CliError(str(exc)) from exc
    target = config.user_config_file(ctx.home)
    try:
        config.update_user_file(target, settings.nested(keys, value))
    except (TypeError, ValueError) as exc:
        msg = f"cannot update {target}: {exc}"
        raise CliError(msg) from exc
    ctx.say(f"set {'.'.join(keys)}={settings.render_value(value)} in {target}")


def config_unset(ctx: Context, runtime: str | None, name: str) -> None:
    """Remove a setting from the user file so the lower layers apply again.

    Args:
        ctx: The command context.
        runtime: The runtime whose section holds the setting, or None for the shared top level.
        name: The dotted setting name; it need not be a known setting, so stray keys can be cleaned up.

    Raises:
        CliError: The user file cannot be updated.
    """
    keys = scoped_keys(runtime, config_path(name, min_parts=1))
    target = config.user_config_file(ctx.home)
    try:
        removed = config.remove_user_value(target, keys)
    except (TypeError, ValueError) as exc:
        msg = f"cannot update {target}: {exc}"
        raise CliError(msg) from exc
    ctx.say(f"unset {'.'.join(keys)} in {target}" if removed else f"{'.'.join(keys)} is not set in {target}")


def cmd_config(ctx: Context, args: argparse.Namespace) -> int:
    """Run `config list|get|set|unset`.

    Args:
        ctx: The command context.
        args: The parsed arguments, for operands, runtime and show_origin.

    Returns:
        EXIT_OK.
    """
    action, operands, runtime = config_request(args)
    if action == "list":
        for name, setting in runtime_settings(ctx, runtime).items():
            ctx.say(f"{name}={settings.render_value(setting.value)}  # {setting.origin}")
    elif action == "get":
        config_get(ctx, runtime, operands[0], show_origin=args.show_origin)
    elif action == "set":
        config_set(ctx, runtime, *operands)
    else:
        config_unset(ctx, runtime, operands[0])
    return EXIT_OK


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
    overrides = package_overrides(ctx, args.settings)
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
        True for a non-empty list of `{runtime, profile, component}` objects with absolute profiles.
    """
    return (
        isinstance(targets, list)
        and bool(targets)
        and all(
            isinstance(item, dict)
            and set(item) == {"runtime", "profile", "component"}
            and isinstance(item["runtime"], str)
            and isinstance(item["component"], str)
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
    wanted = {(item["runtime"], item["profile"], item["component"]) for item in pending["targets"]}
    current = recorded_targets(record)
    added = [target for target in current if (target.runtime, str(target.profile), target.component) not in wanted]
    if added:
        names = ", ".join(f"{target.runtime} {target.component} ({target.profile})" for target in added)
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
    targets = [
        {"runtime": target.runtime, "profile": str(target.profile), "component": target.component}
        for target in recorded_targets(record)
    ]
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

    Every path reinstalls every recorded target with its recorded profile and component. Only a
    run from outside the recorded source checkout looks up published releases.

    Args:
        ctx: The command context.

    Returns:
        The installer exit code.
    """
    require_own_kit(ctx)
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
        names = ", ".join(f"{item['runtime']} {item['component']} ({item['profile']})" for item in pending["targets"])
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
        return command(ctx, runtimes, components, dry_run=True)
    ctx.home.mkdir(parents=True, exist_ok=True)
    with directory_lock(ctx.home):
        if args.release_update:
            return apply_staged_update(ctx)
        return command(ctx, runtimes, components, dry_run=False)


def check_flags(args: argparse.Namespace) -> None:
    """Reject flags the selected command does not support.

    Args:
        args: The parsed arguments.

    Raises:
        CliError: A supplied flag does not apply to the command.
    """
    if args.settings and args.command != "package":
        msg = "--set is only supported by package; change a setting with `config set`"
        raise CliError(msg)
    if args.operands and args.command != "config":
        msg = f"unexpected arguments: {' '.join(args.operands)}"
        raise CliError(msg)
    if args.release_update and (args.command != "install" or args.dry_run or args.runtime or args.component):
        msg = "invalid flags for staged release installation"
        raise CliError(msg)
    if args.command == "update" and (
        args.runtime or args.component or args.out or args.marketplace or args.source_revision
    ):
        msg = "update accepts --home, --apply and --dry-run"
        raise CliError(msg)
    if args.command == "config" and (
        args.component or args.out or args.marketplace or args.source_revision or args.apply or args.dry_run
    ):
        msg = "config accepts --home, --runtime and --show-origin"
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
    if args.command not in {"package", "config"}:
        ctx = replace(ctx, home=install.locate(ctx.home))
    if args.command == "update":
        return update_apply(ctx) if args.apply and not args.dry_run else update_check(ctx)
    if args.command == "package":
        return cmd_package(ctx, runtimes, args)
    if args.command == "config":
        return cmd_config(ctx, args)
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
    result = argparse.ArgumentParser(
        prog="context-guard",
        description=__doc__.splitlines()[0],
        epilog=f"`{BRIEF_COMMAND}` takes its own arguments: see `{BRIEF_COMMAND} --help`.",
    )
    result.add_argument("command", choices=COMMANDS)
    result.add_argument(
        "operands", nargs="*", metavar="ARG", help="config: list | get NAME | set NAME VALUE | unset NAME"
    )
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
    result.add_argument(
        "--set",
        dest="settings",
        action="append",
        default=[],
        metavar="SECTION.KEY=VALUE",
        help="package: bake a setting into the package (repeatable); change settings with `config set`",
    )
    result.add_argument("--show-origin", action="store_true", help="config get: also print the layer of the value")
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
    words = sys.argv[1:] if argv is None else argv
    if words[:1] == [BRIEF_COMMAND]:
        return brief_command.main(words[1:], out, any_home=True)
    arguments = parser()
    args = arguments.parse_intermixed_args(words)
    if args.command not in {"update", "config"} and not args.runtime and not args.release_update:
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
