#!/usr/bin/env python3
"""context-guard install|uninstall|doctor|status|package|update for Cursor, Codex, Genie and Claude Code.

Exit codes: 0 success, 1 conflicts were skipped or doctor found problems, 2 the command
could not run (bad arguments, missing adapter mapping, no usable interpreter, I/O error).
Hook trust is never written: review new hooks through each runtime's own controls.
`package` renders a self-contained plugin into <--out>/<runtime> instead of installing into a
home; its --set values are baked into the package rather than written to the user config.
"""

import argparse
import datetime as dt
import importlib
import json
import re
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
from core import build_info, config, events, install, kit, package, releases
from core.install_spec import InstallSpec
from core.state import directory_lock, file_lock, read_json, write_json

ROOT = Path(__file__).resolve().parent
RUNTIMES = tuple(discover())
COMMANDS = ("install", "uninstall", "doctor", "status", "package", "update")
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

    def manifest_file(self, runtime: str) -> Path:
        """Locate a runtime's install manifest in the home.

        Args:
            runtime: The manifest name of the runtime, or "kit".

        Returns:
            The manifest path.

        Raises:
            CliError: The selected profile directory is invalid.
        """
        name = runtime
        if runtime in RUNTIMES:
            identity = getattr(self.load_mapping(runtime), "install_identity", None)
            if identity is not None:
                try:
                    name = identity(self.home, runtime)
                except ValueError as exc:
                    msg = f"{runtime}: cannot resolve the install profile: {exc}"
                    raise CliError(msg) from exc
        return install.manifest_path(self.home, name)

    def manifest(self, runtime: str) -> dict:
        """Read a runtime's validated install manifest.

        Args:
            runtime: The manifest name of the runtime, or "kit".

        Returns:
            The manifest, empty when not installed.
        """
        return install.read_manifest(self.manifest_file(runtime))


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


def runtime_spec(ctx: Context, runtime: str) -> InstallSpec:
    """Render one runtime's install spec through its adapter mapping.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        The spec, which targets the kit and its venv python.

    Raises:
        CliError: The mapping is unavailable, cannot render, or returns another runtime's spec.
    """
    try:
        mapping = ctx.load_mapping(runtime)
        build = mapping.install_spec
    except (ImportError, AttributeError) as exc:
        msg = f"adapters/{runtime}/mapping.py is unavailable: {exc}"
        raise CliError(msg) from exc
    try:
        spec = build(ctx.home, ctx.kit, kit.venv_python(ctx.kit), runtime_config(ctx, runtime))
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


def install_plans(ctx: Context, specs: dict[str, InstallSpec], *, force: bool) -> list[install.Plan]:
    """Plan the kit install and every runtime install.

    Args:
        ctx: The command context.
        specs: Runtime names mapped to their specs.
        force: Whether to replace user-edited files.

    Returns:
        The kit plan first, then one plan per runtime.
    """
    extra = {"source": str(ctx.source), **build_info.identify(ctx.source)}
    plans = [install.plan(kit_spec(ctx), ctx.manifest(kit.KIT_RUNTIME), force=force, extra=extra)]
    plans += [install.plan(spec, ctx.manifest(rt), force=force) for rt, spec in specs.items()]
    return plans


def cmd_install(
    ctx: Context, runtimes: tuple[str, ...], *, dry_run: bool, force: bool, require_clean: bool = False
) -> int:
    """Install the kit, its venv and the given runtimes.

    Args:
        ctx: The command context.
        runtimes: The runtimes to install.
        dry_run: Whether to only print the plan.
        force: Whether to replace user-edited files, keeping backups.
        require_clean: Whether any conflict prevents all writes.

    Returns:
        EXIT_ISSUES when conflicts were skipped, otherwise EXIT_OK.
    """
    specs = {runtime: runtime_spec(ctx, runtime) for runtime in runtimes}
    plans = install_plans(ctx, specs, force=force)
    conflicts = report(ctx, plans, dry_run=dry_run)
    if require_clean and conflicts:
        return EXIT_ISSUES
    base = kit.venv_base(ctx.kit, ctx.toolchain)
    if dry_run:
        venv = f"would create {kit.venv_dir(ctx.kit)} from {base}" if base else "kit venv is usable"
        ctx.say(f"[kit] {venv}", "Dry run: nothing was written.")
        return EXIT_ISSUES if conflicts else EXIT_OK
    backups = install.backup_dir(ctx.home)
    install.apply(plans[0], ctx.manifest_file(kit.KIT_RUNTIME), backups)
    python = kit.create_kit_venv(ctx.kit, base, ctx.toolchain) if base else kit.venv_python(ctx.kit)
    for plan in plans[1:]:
        install.apply(plan, ctx.manifest_file(plan.runtime), backups)
    ctx.say(
        f"[kit] hooks run {python}",
        f"Installed {', '.join(runtimes)}. Start a new session to load the hooks; "
        "hook trust is unchanged, review new hooks in each runtime.",
    )
    if conflicts:
        ctx.say("Some files were skipped because of conflicts (see above).")
    return EXIT_ISSUES if conflicts else EXIT_OK


def kit_removal(ctx: Context, *, force: bool) -> install.Plan | None:
    """Plan removal of the kit, its venv and its bytecode caches.

    Args:
        ctx: The command context.
        force: Whether to remove user-edited kit files.

    Returns:
        The plan, or None when the kit is not installed.
    """
    manifest = ctx.manifest(kit.KIT_RUNTIME)
    if not manifest:
        return None
    plan = install.plan_uninstall(InstallSpec(kit.KIT_RUNTIME), manifest, force=force)
    venv = kit.venv_dir(ctx.kit)
    if venv.exists() or venv.is_symlink():
        plan.changes.append(install.Change(install.REMOVE_TREE, venv, reason="venv", backup=False))
    plan.changes += [
        install.Change(install.REMOVE_TREE, cache, reason="bytecode", backup=False)
        for cache in kit.bytecode_dirs(ctx.kit)
    ]
    return plan


def uninstall_plans(ctx: Context, runtimes: tuple[str, ...], *, force: bool) -> list[install.Plan]:
    """Plan the uninstall of the given runtimes, and of the kit once no runtime is left.

    Args:
        ctx: The command context.
        runtimes: The runtimes to uninstall; ones not installed are reported.
        force: Whether to remove user-edited files.

    Returns:
        One plan per installed runtime, then the kit plan when the kit goes too.
    """
    plans = []
    for runtime in runtimes:
        manifest = ctx.manifest(runtime)
        if manifest:
            plans.append(install.plan_uninstall(runtime_spec(ctx, runtime), manifest, force=force))
        else:
            ctx.say(f"[{runtime}] not installed")
    removed = {plan.runtime for plan in plans if plan.manifest is None}
    remaining = [rt for rt in RUNTIMES if rt not in removed and ctx.manifest(rt)]
    kit_plan = None if remaining or other_profile_installs(ctx, removed) else kit_removal(ctx, force=force)
    return plans + ([kit_plan] if kit_plan else [])


def other_profile_installs(ctx: Context, removed: set[str]) -> bool:
    """Tell whether another profile still needs the shared kit after an uninstall.

    Args:
        ctx: The command context.
        removed: Runtimes whose selected profile will be fully removed.

    Returns:
        True when a runtime install manifest survives outside the removed profiles.
    """
    removed_files = {ctx.manifest_file(runtime) for runtime in removed}
    pattern = "(?:" + "|".join(RUNTIMES) + r")(?:-[0-9a-f]{32})?"
    state = config.kit_root(ctx.home) / "state"
    return any(
        path not in removed_files and re.fullmatch(pattern, path.parent.name)
        for path in state.glob(f"*/{install.MANIFEST_NAME}")
        if path.is_file()
    )


def cmd_uninstall(ctx: Context, runtimes: tuple[str, ...], *, dry_run: bool, force: bool) -> int:
    """Uninstall the given runtimes, and the kit once no runtime is left.

    Args:
        ctx: The command context.
        runtimes: The runtimes to uninstall.
        dry_run: Whether to only print the plan.
        force: Whether to remove user-edited files, keeping backups.

    Returns:
        EXIT_ISSUES when edited files were kept, otherwise EXIT_OK.
    """
    plans = uninstall_plans(ctx, runtimes, force=force)
    conflicts = report(ctx, plans, dry_run=dry_run)
    if dry_run:
        ctx.say("Dry run: nothing was changed.")
        return EXIT_ISSUES if conflicts else EXIT_OK
    backups = install.backup_dir(ctx.home)
    for plan in plans:
        install.apply(plan, ctx.manifest_file(plan.runtime), backups)
    if conflicts:
        ctx.say("Edited files were kept (see above); rerun with --force to remove them.")
    return EXIT_ISSUES if conflicts else EXIT_OK


def kit_problems(ctx: Context) -> list[str]:
    """Check the kit files, its interpreter and whether its source moved on.

    Args:
        ctx: The command context.

    Returns:
        One message per problem.
    """
    manifest = ctx.manifest(kit.KIT_RUNTIME)
    python = kit.venv_python(ctx.kit)
    problems = install.doctor(kit_spec(ctx), manifest, ctx.kit, python)
    if manifest:
        found = [kit.interpreter_problem(python, ctx.toolchain), stale_kit_problem(ctx, manifest)]
        problems += [problem for problem in found if problem]
    return problems


def stale_kit_problem(ctx: Context, manifest: dict) -> str | None:
    """Report a kit whose source checkout has a different HEAD.

    Args:
        ctx: The command context.
        manifest: The kit manifest.

    Returns:
        The problem with its update command, or None when the kit is current.
    """
    found = kit.behind(manifest)
    if found is None:
        return None
    source, recorded, current = found
    return (
        f"installed from {source} at {recorded[:8]}, but the repo is now at {current[:8]}; "
        f"update with: {kit.update_command(ctx.home, source)}"
    )


def cmd_doctor(ctx: Context, runtimes: tuple[str, ...]) -> int:
    """Report drift between the rendered install and the home for the kit and the given runtimes.

    Args:
        ctx: The command context.
        runtimes: The runtimes to check.

    Returns:
        EXIT_ISSUES when none is installed or any problem was found, otherwise EXIT_OK.
    """
    found = {kit.KIT_RUNTIME: kit_problems(ctx)}
    installed = [rt for rt in runtimes if ctx.manifest(rt)]
    for runtime in runtimes:
        if runtime not in installed:
            ctx.say(f"[{runtime}] not installed")
            continue
        found[runtime] = install.doctor(
            runtime_spec(ctx, runtime), ctx.manifest(runtime), ctx.kit, kit.venv_python(ctx.kit)
        )
    for runtime, problems in found.items():
        ctx.say(*([f"[{runtime}] {problem}" for problem in problems] or [f"[{runtime}] ok"]))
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


def runtime_status(ctx: Context, runtime: str) -> str:
    """Summarize one runtime's install and events.

    Args:
        ctx: The command context.
        runtime: The runtime name.

    Returns:
        One status line.
    """
    manifest = ctx.manifest(runtime)
    if not manifest:
        return f"[{runtime}] not installed"
    counts = ", ".join(f"{len(manifest.get(section, {}))} {section}" for section in install.SECTIONS)
    return f"[{runtime}] installed {manifest.get('installed_at', '?')}: {counts}; {event_summary(ctx, runtime)}"


def kit_source_lines(manifest: dict) -> list[str]:
    """Describe the kit's source checkout, its build identity and whether the checkout moved on.

    Args:
        manifest: The kit manifest; a manifest without `dirty` or `provenance` reports unknown.

    Returns:
        One line, or none when no source is recorded.
    """
    source = manifest.get("source")
    if not source:
        return []
    line = f"[kit] source {source}, {build_info.describe(manifest)}"
    found = kit.behind(manifest)
    if found is not None:
        line += f"; behind: repo at {found[2][:8]}"
    return [line]


def cmd_status(ctx: Context, runtimes: tuple[str, ...]) -> int:
    """Print the kit's and the given runtimes' install status.

    Args:
        ctx: The command context.
        runtimes: The runtimes to report.

    Returns:
        EXIT_OK.
    """
    manifest = ctx.manifest(kit.KIT_RUNTIME)
    if manifest:
        version = ctx.toolchain.version(kit.venv_python(ctx.kit))
        python = f"{version[0]}.{version[1]}" if version else "not runnable"
        ctx.say(
            f"[kit] version {manifest.get('version', 'unknown')}, hash {install.manifest_hash(manifest)}, "
            f"{len(manifest['files'])} files, python {python}, installed {manifest.get('installed_at', '?')}"
        )
        ctx.say(*kit_source_lines(manifest))
    else:
        ctx.say("[kit] not installed")
    ctx.say(*(runtime_status(ctx, runtime) for runtime in runtimes))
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
    source, profiles = pending.get("source"), pending.get("profiles")
    if not pending and not path.exists():
        return {}
    if (
        not isinstance(source, str)
        or Path(source).resolve().parent != path.parent.resolve()
        or not isinstance(profiles, dict)
        or not profiles
        or not all(rt in RUNTIMES and isinstance(profile, str) for rt, profile in profiles.items())
        or not isinstance(pending.get("commit"), str)
        or not kit.COMMIT.fullmatch(pending["commit"])
    ):
        msg = f"cannot read the pending release update at {path}"
        raise CliError(msg)
    return pending


def apply_staged_update(ctx: Context) -> int:
    """Apply the pending release under the same home lock as install and uninstall.

    Args:
        ctx: The staged installer's command context.

    Returns:
        The installer exit code, or success if all selected runtimes were removed.

    Raises:
        CliError: The staged checkout, target profiles or installed version changed.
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
    profiles = pending["profiles"]
    if any(ctx.manifest_file(runtime).parent.name != profile for runtime, profile in profiles.items()):
        msg = "resume the update with the same runtime profiles used when it started"
        raise CliError(msg)
    runtimes = tuple(runtime for runtime in profiles if ctx.manifest(runtime))
    if not runtimes:
        ctx.say("The selected script runtimes have been removed.")
        return EXIT_OK
    installed = ctx.manifest(kit.KIT_RUNTIME)
    current = releases.version_tuple(installed.get("version"))
    target = releases.version_tuple(kit.source_version(ctx.source))
    if current > target or (current == target and installed.get("commit") != commit):
        msg = "the installed kit has changed since this release update started"
        raise CliError(msg)
    return cmd_install(ctx, runtimes, dry_run=False, force=False, require_clean=True)


def run_pending_update(ctx: Context, pending: dict) -> int:
    """Run the pending installer and retire the receipt once it succeeds.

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
    argv = kit.update_argv(ctx.home, source, list(pending["profiles"]))
    if not Path(argv[0]).is_file():
        argv[0] = str(ctx.toolchain.find_python())
    try:
        result = subprocess.run([*argv, "--release-update"], timeout=kit.TOOL_SECONDS, check=False)  # noqa: S603
    except subprocess.TimeoutExpired as exc:
        msg = "release installer timed out; run update --apply to resume it"
        raise CliError(msg) from exc
    if result.returncode == EXIT_OK:
        update_receipt(ctx).unlink()
    return result.returncode


def stage_update(ctx: Context, release: releases.Release) -> int:
    """Stage a published release and record the selected installations before applying.

    Args:
        ctx: The command context.
        release: The newer stable release.

    Returns:
        The installer exit code.

    Raises:
        CliError: No script-installed runtimes are active.
        OSError: The staged release could not be recorded.
        ReleaseError: The release could not be staged or verified.
    """
    profiles = {rt: ctx.manifest_file(rt).parent.name for rt in RUNTIMES if ctx.manifest(rt)}
    if not profiles:
        msg = "no script-installed runtimes in the active profiles"
        raise CliError(msg)
    path = update_receipt(ctx)
    source = Path(tempfile.mkdtemp(prefix=f"{release.tag}-", dir=path.parent)).resolve()
    try:
        releases.stage(release, source)
        pending = {"source": str(source), "commit": kit.source_commit(source), "profiles": profiles}
        write_json(path, pending)
    except OSError, releases.ReleaseError:
        shutil.rmtree(source)
        raise
    return run_pending_update(ctx, pending)


def cmd_update(ctx: Context, *, apply: bool) -> int:
    """Check for a newer published release and install it only when requested.

    Args:
        ctx: The command context.
        apply: Whether to stage or resume release application.

    Returns:
        The command's exit code.
    """
    if apply:
        with file_lock(update_receipt(ctx).parent / "update.lock"):
            pending = pending_update(ctx)
            if pending:
                return run_pending_update(ctx, pending)
            release = releases.available(ctx.manifest(kit.KIT_RUNTIME))
            if release:
                return stage_update(ctx, release)
    else:
        pending = pending_update(ctx)
        if pending:
            names = ", ".join(pending["profiles"])
            ctx.say(f"Context Guard update pending for {names}. Run update --apply to resume it.")
            return EXIT_OK
        release = releases.available(ctx.manifest(kit.KIT_RUNTIME))
        if release:
            ctx.say(f"Context Guard {release.tag} is available. Run update --apply to install it.")
            return EXIT_OK
    ctx.say("No newer stable Context Guard release is available.")
    return EXIT_OK


def mutate_installation(ctx: Context, runtimes: tuple[str, ...], args: argparse.Namespace) -> int:
    """Serialize installer changes without writing during a preview.

    Args:
        ctx: The command context.
        runtimes: The selected runtimes.
        args: The installer's parsed arguments.

    Returns:
        The install or uninstall exit code.
    """
    if args.dry_run:
        command = cmd_install if args.command == "install" else cmd_uninstall
        return command(ctx, runtimes, dry_run=True, force=args.force)
    ctx.home.mkdir(parents=True, exist_ok=True)
    with directory_lock(ctx.home):
        if args.release_update:
            return apply_staged_update(ctx)
        command = cmd_install if args.command == "install" else cmd_uninstall
        return command(ctx, runtimes, dry_run=False, force=args.force)


def dispatch(ctx: Context, runtimes: tuple[str, ...], args: argparse.Namespace) -> int:
    """Run the requested command with its supported settings and flags.

    Args:
        ctx: The command context.
        runtimes: The selected runtimes.
        args: The parsed arguments.

    Returns:
        The command's exit code.

    Raises:
        CliError: The command does not accept a supplied flag.
    """
    if args.release_update and (args.command != "install" or args.dry_run or args.force or args.settings):
        msg = "invalid flags for staged release installation"
        raise CliError(msg)
    if args.command == "update":
        if args.runtime or args.force or args.settings or args.out or args.marketplace or args.source_revision:
            msg = "update accepts --home, --apply and --dry-run"
            raise CliError(msg)
        return cmd_update(ctx, apply=args.apply and not args.dry_run)
    if args.apply:
        msg = "--apply is only supported by update"
        raise CliError(msg)
    if args.command == "package":
        return cmd_package(ctx, runtimes, args)
    if args.settings:
        apply_settings(ctx, args.settings, dry_run=args.dry_run)
    if args.command in {"install", "uninstall"}:
        return mutate_installation(ctx, runtimes, args)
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
    result.add_argument("--home", type=Path, default=Path.home(), help="home directory to install into")
    result.add_argument("--release-update", action="store_true", help=argparse.SUPPRESS)
    result.add_argument("--apply", action="store_true", help="update: install the newer published release")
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
    if args.command != "update" and not args.runtime:
        arguments.error("the following arguments are required: --runtime")
    ctx = Context(
        args.home.expanduser().absolute(), source, toolchain or kit.Toolchain(), load_mapping, out or sys.stdout
    )
    runtimes = RUNTIMES if "all" in args.runtime else tuple(dict.fromkeys(args.runtime))
    try:
        return dispatch(ctx, runtimes, args)
    except (CliError, kit.ToolchainError, releases.ReleaseError, OSError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
