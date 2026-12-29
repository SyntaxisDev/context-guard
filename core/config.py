"""One configuration precedence path for every runtime.

content/defaults.json, then the adapter's config.json, then the user's
~/.context-guard/config.json (top level, then its runtimes.<runtime> section),
then CONTEXT_GUARD_<SECTION>_<KEY> environment variables. User and environment
values must match the type of the shipped value they replace and respect its
minimum (MINIMUMS); malformed or below-minimum values are ignored. Unknown keys
are kept. The BRIEF store (BRIEF_DIR) belongs to the whole home: a runtimes.<runtime>
section cannot set it, and a value that depends on the working directory is ignored.
"""

import copy
import json
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from core import compose
from core.state import file_lock, read_json, write_json

DEFAULTS_FILE = Path(__file__).resolve().parent.parent / "content" / "defaults.json"
KIT_DIRNAME = ".context-guard"
KIT_NAME = "kit"
HOME_ENV = "CONTEXT_GUARD_HOME"
RUNTIMES_KEY = "runtimes"
BRIEF_DIR = ("paths", "brief_dir")
MISSING = object()
TRUE_WORDS = {"1", "true", "yes", "on"}
FALSE_WORDS = {"0", "false", "no", "off"}
MINIMUMS = {
    "context_budget": {"session_bytes": compose.MIN_SESSION_BYTES, "note_bytes": compose.MIN_NOTE_BYTES},
    "reminders": {"growth_tokens": 1},
}


@dataclass(frozen=True)
class ConfigSources:
    """The files one runtime's configuration is merged from, lowest precedence first.

    Attributes:
        runtime: Runtime name selecting the user file's `runtimes.<runtime>` section.
        defaults: Shipped defaults file.
        adapter: The adapter's config.json, or None when the runtime ships none.
        user: The user's config.json; it may be missing.
    """

    runtime: str
    defaults: Path
    adapter: Path | None
    user: Path


def kit_root(home: Path) -> Path:
    """Return the context-guard directory inside a home.

    Args:
        home: Home directory context-guard is installed into.

    Returns:
        `<home>/.context-guard`.
    """
    return home / KIT_DIRNAME


def installed_kit(kit: Path) -> bool:
    """Tell whether a kit directory is an installed kit rather than a source checkout.

    Args:
        kit: Directory the running hook code lives in.

    Returns:
        True when `kit` is `<home>/.context-guard/kit`.
    """
    return kit.name == KIT_NAME and kit.parent.name == KIT_DIRNAME


def home_override(environ: Mapping[str, str] | None) -> Path | None:
    """Return the home named by CONTEXT_GUARD_HOME, if it is set to valid text.

    Args:
        environ: Environment to read; None reads the process environment.

    Returns:
        The expanded override path, or None when it is unset, empty or not valid text.
    """
    override = (os.environ if environ is None else environ).get(HOME_ENV, "")
    return Path(override).expanduser() if override and valid_text(override) else None


def resolve_home(kit: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Return the home a hook or command acts on.

    CONTEXT_GUARD_HOME wins, then the home an installed kit (<home>/.context-guard/kit) lives in,
    then the user's home, so a kit installed with --home never writes state into another home.

    Args:
        kit: Directory the running hook code lives in.
        environ: Environment to read; None reads the process environment.

    Returns:
        The resolved home directory.
    """
    override = home_override(environ)
    if override is not None:
        return override
    if installed_kit(kit):
        return kit.parent.parent
    return Path.home()


def foreign_home(kit: Path, environ: Mapping[str, str] | None = None) -> bool:
    """Tell whether an installed kit must stand aside because CONTEXT_GUARD_HOME names another home.

    Every kit registered with the runtime fires, and only the kit installed in that home may act there.

    Args:
        kit: Directory the running hook code lives in.
        environ: Environment to read; None reads the process environment.

    Returns:
        True when `kit` is installed and the override resolves to a different home.
    """
    override = home_override(environ)
    if override is None or not installed_kit(kit):
        return False
    return override.resolve() != kit.parent.parent.resolve()


def user_config_file(home: Path) -> Path:
    """Return the user's configuration file in a home.

    Args:
        home: Home directory context-guard is installed into.

    Returns:
        `<home>/.context-guard/config.json`.
    """
    return kit_root(home) / "config.json"


def sources_for(runtime: str, home: Path, adapter: Path | None) -> ConfigSources:
    """Build the configuration sources for one runtime in one home.

    Args:
        runtime: Runtime name.
        home: Home directory holding the user file.
        adapter: The adapter's config.json, or None.

    Returns:
        The shipped defaults, the adapter file and the user file for `runtime`.
    """
    return ConfigSources(runtime, DEFAULTS_FILE, adapter, user_config_file(home))


def expand_path(value: str, home: Path) -> Path:
    """Expand a leading ~ against an explicit home rather than the process environment.

    Args:
        value: Path text, possibly starting with `~` or `~/`.
        home: Home directory that `~` stands for.

    Returns:
        The path with `~` replaced by `home`; other paths are returned unchanged.
    """
    if value == "~" or value.startswith("~/"):
        return home / value[2:]
    return Path(value)


def brief_dir(config: dict, home: Path) -> Path:
    """Return the BRIEF store in a loaded configuration, the same one whichever runtime it was loaded for.

    Args:
        config: Loaded configuration with `paths.brief_dir`.
        home: Home directory that `~` stands for.

    Returns:
        The expanded BRIEF directory.
    """
    section, key = BRIEF_DIR
    return expand_path(config[section][key], home)


def brief_store(home: Path) -> Path:
    """Locate the home's BRIEF store for callers that act for no runtime.

    Args:
        home: Home directory holding the user file.

    Returns:
        The BRIEF directory that the hooks of every runtime use.
    """
    return brief_dir(load_config(sources_for("", home, None)), home)


def retired_store(home: Path) -> Path:
    """The default handoff directory of earlier versions, whose files stay the user's.

    Args:
        home: Home directory of the user.

    Returns:
        The directory an earlier version's access grant names unless the user chose another.
    """
    return kit_root(home) / "handoffs"


def state_dir(config: dict, home: Path, runtime: str) -> Path:
    """Return one runtime's session state directory.

    Args:
        config: Loaded configuration with `paths.state_dir`.
        home: Home directory that `~` stands for.
        runtime: Runtime name; each runtime gets its own subdirectory.

    Returns:
        The expanded state directory for `runtime`.
    """
    return expand_path(config["paths"]["state_dir"], home) / runtime


def deep_merge(base: dict, extra: Mapping) -> dict:
    """Merge `extra` into `base` in place, recursing where both sides hold objects.

    Args:
        base: Mapping to update; nested dicts are updated in place.
        extra: Values to copy over `base`; they are deep-copied.

    Returns:
        `base`, updated.
    """
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def valid_text(value: object) -> bool:
    """Tell whether a value is a string that can be stored and passed on safely.

    Args:
        value: Candidate value.

    Returns:
        True for a string without NUL characters that encodes as UTF-8.
    """
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def valid_override(value: object, default: object) -> bool:
    """Tell whether a user or environment value may replace a shipped value.

    Args:
        value: Candidate override.
        default: The shipped value it would replace; its type sets the expected type. Lists of one
            item type require every override item to be valid for the first default item.

    Returns:
        True when `value` has the shipped value's type and is well formed (finite floats, valid text).
    """
    if isinstance(default, dict):
        return isinstance(value, dict)
    if isinstance(default, bool):
        return type(value) is bool
    if isinstance(default, int):
        return type(value) is int
    if isinstance(default, float):
        try:
            return type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            return False
    if isinstance(default, str):
        return valid_text(value)
    if isinstance(default, list):
        if not isinstance(value, list):
            return False
        if default and all(type(item) is type(default[0]) for item in default):
            return all(valid_override(item, default[0]) for item in value)
        return True
    return type(value) is type(default)


def value_problem(section: str, key: str, value: object) -> str | None:
    """Explain why a setting cannot hold a value of the right type.

    Args:
        section: The setting's section.
        key: The setting's key.
        value: The candidate value.

    Returns:
        What the setting requires, when `value` is below its minimum or names a BRIEF store that would depend on the
        working directory; otherwise None.
    """
    floor = MINIMUMS.get(section, {}).get(key)
    if floor is not None and type(value) in (int, float) and value < floor:
        return f"must be at least {floor}"
    if (section, key) == BRIEF_DIR and isinstance(value, str) and not expand_path(value, Path("/")).is_absolute():
        return "must be an absolute path or start with ~/"
    return None


def keeping_valid(config: dict, apply: Callable[[], None]) -> None:
    """Apply one override layer, then restore any value it set that `value_problem` rejects.

    Args:
        config: Configuration the layer updates in place.
        apply: Applies the layer.
    """
    limited = [BRIEF_DIR, *((section, key) for section, keys in MINIMUMS.items() for key in keys)]
    before = {
        (section, key): config[section][key]
        for section, key in limited
        if isinstance(config.get(section), dict) and key in config[section]
    }
    apply()
    for (section, key), value in before.items():
        if isinstance(config.get(section), dict) and value_problem(section, key, config[section].get(key)):
            config[section][key] = value


def merge_user_overrides(base: dict, extra: Mapping) -> None:
    """Merge user values into `base` in place, keeping only valid overrides of shipped values.

    Unknown keys are added.

    Args:
        base: Configuration to update.
        extra: User values.
    """
    for key, value in extra.items():
        if key not in base:
            base[key] = copy.deepcopy(value)
        elif valid_override(value, base[key]):
            if isinstance(base[key], dict):
                merge_user_overrides(base[key], value)
            else:
                base[key] = copy.deepcopy(value)


def parse_env_value(raw: str, default: object) -> object:
    """Parse an environment variable as the type of the shipped value it overrides.

    Args:
        raw: Environment variable text.
        default: The shipped value; booleans accept TRUE_WORDS and FALSE_WORDS, lists are comma-separated.

    Returns:
        The parsed value; strings and other types are returned as `raw`.

    Raises:
        ValueError: When `raw` is not a boolean word, int or float as `default` requires.
    """
    if isinstance(default, bool):
        lowered = raw.strip().lower()
        if lowered in TRUE_WORDS:
            return True
        if lowered in FALSE_WORDS:
            return False
        raise ValueError(raw)
    if isinstance(default, int):
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    if isinstance(default, list):
        return [item.strip() for item in raw.split(",") if item.strip()]
    return raw


def env_name(section: str, key: str) -> str:
    """Return the environment variable that overrides one setting.

    Args:
        section: The setting's section.
        key: The setting's key.

    Returns:
        `CONTEXT_GUARD_<SECTION>_<KEY>`, upper-cased.
    """
    return f"CONTEXT_GUARD_{section}_{key}".upper()


def env_overrides(schema: dict, environ: Mapping[str, str]) -> dict[str, dict]:
    """Collect the valid CONTEXT_GUARD_<SECTION>_<KEY> overrides of scalar and list settings.

    Unparsable or invalid values are ignored.

    Args:
        schema: Shipped configuration whose values set each key's type.
        environ: Environment to read.

    Returns:
        Sections mapped to the parsed values their environment variables set.
    """
    found: dict[str, dict] = {}
    for section, values in schema.items():
        if not isinstance(values, dict):
            continue
        for key, default in values.items():
            raw = environ.get(env_name(section, key))
            if raw is None or isinstance(default, dict):
                continue
            try:
                value = parse_env_value(raw, default)
            except ValueError:
                continue
            if valid_override(value, default):
                found.setdefault(section, {})[key] = value
    return found


def apply_env(config: dict, schema: dict, environ: Mapping[str, str]) -> None:
    """Apply CONTEXT_GUARD_<SECTION>_<KEY> overrides of scalar and list settings in place.

    Args:
        config: Configuration to update.
        schema: Shipped configuration whose values set each key's type.
        environ: Environment to read.
    """
    for section, values in env_overrides(schema, environ).items():
        if isinstance(config.get(section), dict):
            config[section].update(values)


def read_user_file(path: Path) -> tuple[dict, bool]:
    """Read the user file once, telling an absent file from an unreadable one.

    Args:
        path: The file to read.

    Returns:
        The JSON object and False; or an empty object and False for a missing or whitespace-only
        file; or an empty object and True for a file that exists but is not a readable JSON object.
    """
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}, False
    except OSError, UnicodeDecodeError:
        return {}, True
    if not text.strip():
        return {}, False
    try:
        data = json.loads(text)
    except ValueError:
        return {}, True
    return (data, False) if isinstance(data, dict) else ({}, True)


def read_user_layers(sources: ConfigSources) -> tuple[dict, dict]:
    """Read the settings a user file holds for one runtime.

    All runtimes share one BRIEF store, so a store in the runtime's section is left out.

    Args:
        sources: The files; only the user file is read.

    Returns:
        The shared top level and the runtime's own section, each empty when missing or malformed.
    """
    shared, _ = read_user_file(sources.user)
    runtimes = shared.pop(RUNTIMES_KEY, None)
    own = runtimes.get(sources.runtime) if isinstance(runtimes, dict) else None
    if not isinstance(own, dict):
        return shared, {}
    section, key = BRIEF_DIR
    if isinstance(own.get(section), dict):
        own[section].pop(key, None)
    return shared, own


def load_config(sources: ConfigSources, environ: Mapping[str, str] | None = None) -> dict:
    """Load one runtime's configuration in precedence order.

    Missing or malformed files count as empty.

    Args:
        sources: Files to merge.
        environ: Environment to read; None reads the process environment.

    Returns:
        The merged configuration.
    """
    config = read_json(sources.defaults)
    if sources.adapter is not None:
        deep_merge(config, read_json(sources.adapter))
    schema = copy.deepcopy(config)
    for layer in read_user_layers(sources):
        keeping_valid(config, partial(merge_user_overrides, config, layer))
    keeping_valid(config, lambda: apply_env(config, schema, os.environ if environ is None else environ))
    return config


@dataclass(frozen=True)
class Setting:
    """One effective setting and the layer that supplied its value.

    Attributes:
        value: The effective value.
        origin: The layer: `default`, `adapter`, `user`, `user runtimes.<runtime>`
            or `env <VARIABLE>`.
    """

    value: object
    origin: str


def flatten(config: Mapping, prefix: str = "") -> dict[str, object]:
    """Flatten nested objects into dotted paths; lists and empty objects are leaves.

    Args:
        config: Configuration or one of its sections.
        prefix: Dotted path of `config` itself.

    Returns:
        Dotted path to leaf value.
    """
    leaves: dict[str, object] = {}
    for key, value in config.items():
        path = f"{prefix}{key}"
        if isinstance(value, Mapping) and value:
            leaves.update(flatten(value, f"{path}."))
        else:
            leaves[path] = value
    return leaves


def same_value(first: object, second: object) -> bool:
    """Compare two JSON values by type and content, so `True` never equals `1`.

    Args:
        first: One value, or MISSING.
        second: The other.

    Returns:
        True when `first` is present and both serialize identically.
    """
    return first is not MISSING and json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def effective_settings(sources: ConfigSources, environ: Mapping[str, str] | None = None) -> dict[str, Setting]:
    """Explain `load_config`: every effective setting with the layer that supplied it.

    A setting's origin is the highest-precedence layer that holds the effective value; a layer whose
    value was ignored as invalid never matches. The values are those of `load_config`.

    Args:
        sources: Files to merge.
        environ: Environment to read; None reads the process environment.

    Returns:
        Dotted path to setting, in file order.
    """
    env = os.environ if environ is None else environ
    effective = load_config(sources, env)
    defaults = read_json(sources.defaults)
    adapter = read_json(sources.adapter) if sources.adapter is not None else {}
    schema = deep_merge(copy.deepcopy(defaults), adapter)
    user, section = read_user_layers(sources)
    layers = (
        ("env", env_overrides(schema, env)),
        (f"user {RUNTIMES_KEY}.{sources.runtime}", section),
        ("user", user),
        ("adapter", adapter),
        ("default", defaults),
    )
    found: dict[str, Setting] = {}
    named = [(name, flatten(layer)) for name, layer in layers]
    for path, value in flatten(effective).items():
        origin = next(name for name, layer in named if same_value(layer.get(path, MISSING), value))
        if origin == "env":
            origin = f"env {env_name(*path.split('.', 1))}"
        found[path] = Setting(value, origin)
    return found


class ConfigLoader:
    """Own one runtime's sources, its cached configuration and user-file updates.

    Args:
        sources: Files to merge.
        environ: Environment to read; None reads the process environment at each load.
    """

    def __init__(self, sources: ConfigSources, environ: Mapping[str, str] | None = None) -> None:
        self.sources = sources
        self.environ = environ
        self._cache: dict | None = None

    def user_config_path(self) -> Path:
        """Return the user configuration file.

        Returns:
            The user file from the sources.
        """
        return self.sources.user

    def load(self, *, refresh: bool = False) -> dict:
        """Return the configuration, loading it on first use.

        Args:
            refresh: Reload files and environment instead of using the cache.

        Returns:
            A defensive copy of the cached configuration.
        """
        if self._cache is None or refresh:
            self._cache = load_config(self.sources, self.environ)
        return copy.deepcopy(self._cache)

    def update_user_config(self, updates: dict) -> Path:
        """Merge updates into the user file, then reload the configuration.

        Args:
            updates: Values to merge into the user file.

        Returns:
            The user file written.
        """
        path = update_user_file(self.user_config_path(), updates)
        self.load(refresh=True)
        return path


def edit_user_file(path: Path, edit: Callable[[dict], bool]) -> bool:
    """Strictly read the user file, edit it and write it atomically under its lock.

    Args:
        path: User configuration file; a missing file starts empty and invalid JSON propagates its ValueError.
        edit: Changes the loaded object in place and returns whether it changed anything.

    Returns:
        True when the file was written; False when `edit` changed nothing, in which case the file is untouched.

    Raises:
        TypeError: When the file holds JSON that is not an object.
    """
    with file_lock(path.with_name(path.name + ".lock")):
        data = json.loads(path.read_text()) if path.exists() else {}
        if not isinstance(data, dict):
            msg = f"{path} must contain a JSON object"
            raise TypeError(msg)
        if not edit(data):
            return False
        write_json(path, data)
    return True


def update_user_file(path: Path, updates: dict) -> Path:
    """Merge the updates into the user file.

    Args:
        path: User configuration file, read as in `edit_user_file`.
        updates: Values to merge into it.

    Returns:
        `path`, written.
    """

    def merge(data: dict) -> bool:
        deep_merge(data, updates)
        return True

    edit_user_file(path, merge)
    return path


def remove_user_value(path: Path, keys: tuple[str, ...]) -> bool:
    """Remove one key from the user file, then any object the removal leaves empty.

    Args:
        path: User configuration file, read as in `edit_user_file`.
        keys: Path of the key from the top of the file; `("runtimes", "grok", "events", "max_lines")`.

    Returns:
        True when the key was present and removed.
    """

    def remove(data: dict) -> bool:
        parents = [data]
        for key in keys[:-1]:
            child = parents[-1].get(key)
            if not isinstance(child, dict):
                return False
            parents.append(child)
        if keys[-1] not in parents[-1]:
            return False
        del parents[-1][keys[-1]]
        for parent, key in zip(reversed(parents[:-1]), reversed(keys[:-1]), strict=True):
            if parent[key]:
                break
            del parent[key]
        return True

    return edit_user_file(path, remove)
