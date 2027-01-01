"""The combined marketplace tree: every runtime's package, and the native listings, under one root.

`combine` builds the tree from the `<runtime>/` trees `cli.py package --runtime all --marketplace NAME`
writes, without rebuilding any package: each `<runtime>/plugins/<plugin>` is copied to
`plugins/<runtime>/<plugin>` and each runtime's listing is copied to its native location with the
plugin source rewritten to that directory. OpenCode has no listing, because it installs a plugin
from a directory. Codex and Genie share `.agents/plugins/marketplace.json`,
so Codex's entry comes first and Genie's follows. `check_tree` validates a tree, however it was made.
"""

import json
import shutil
from pathlib import Path

from core.package import dump_json
from scripts import build_release

# Runtime -> listing path inside the tree, for runtimes with native marketplaces, and manifest path inside
# the package, for every packaged runtime. Order matters: it is the order of entries in a shared listing.
# `tests/test_marketplace_layout.py` ties these to the adapters.
LISTINGS = {
    "claude": ".claude-plugin/marketplace.json",
    "codex": ".agents/plugins/marketplace.json",
    "copilot": ".github/plugin/marketplace.json",
    "genie": ".agents/plugins/marketplace.json",
}
MANIFESTS = {
    "claude": ".claude-plugin/plugin.json",
    "codex": ".codex-plugin/plugin.json",
    "copilot": ".github/plugin/plugin.json",
    "genie": ".codex-plugin/plugin.json",
    "opencode": "package.json",
}
PROVENANCES = ("git", "declared")


def read_json(path: Path, what: str) -> dict:
    """Read a JSON object.

    Args:
        path: The file.
        what: A description for the message.

    Returns:
        The parsed object.

    Raises:
        ReleaseError: The file is missing, unreadable or not a JSON object.
    """
    try:
        data = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        msg = f"cannot read {what} {path}: {exc}"
        raise build_release.ReleaseError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{what} {path} is not a JSON object"
        raise build_release.ReleaseError(msg)
    return data


def listing_entries(listing: dict, path: Path) -> list[dict]:
    """Return a listing's plugin entries.

    Args:
        listing: The parsed listing.
        path: Where it was read, for the message.

    Returns:
        The entries.

    Raises:
        ReleaseError: `plugins` is not a list of objects.
    """
    entries = listing.get("plugins")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        msg = f"{path}: plugins is not a list of objects"
        raise build_release.ReleaseError(msg)
    return entries


def entry_source(entry: dict) -> str:
    """Return the local source path of a listing entry, in either native form.

    Args:
        entry: A listing entry whose `source` is a path string or `{"source": "local", "path": ...}`.

    Returns:
        The path.

    Raises:
        ReleaseError: The entry has neither form.
    """
    source = entry.get("source")
    if isinstance(source, dict) and source.get("source") == "local":
        source = source.get("path")
    if not isinstance(source, str):
        msg = f"entry {entry.get('name')!r} has no local source path"
        raise build_release.ReleaseError(msg)
    return source


def with_source(entry: dict, source: str) -> dict:
    """Copy an entry with its local source path replaced, keeping its native form.

    Args:
        entry: A listing entry.
        source: The new path.

    Returns:
        The rewritten copy.
    """
    if isinstance(entry["source"], dict):
        return entry | {"source": entry["source"] | {"path": source}}
    return entry | {"source": source}


def retargeted(entry: dict, runtime: str) -> dict:
    """Point an entry at `plugins/<runtime>/<plugin>` instead of `plugins/<plugin>`.

    Args:
        entry: A listing entry from a runtime's own package tree.
        runtime: The runtime owning the entry.

    Returns:
        The rewritten entry.

    Raises:
        ReleaseError: The source is not exactly `./plugins/<entry name>`.
    """
    expected = f"./{build_release.PLUGINS_DIR}/{entry.get('name')}"
    if entry_source(entry) != expected:
        msg = f"{runtime} entry source {entry_source(entry)!r} is not {expected!r}"
        raise build_release.ReleaseError(msg)
    return with_source(entry, f"./{build_release.PLUGINS_DIR}/{runtime}/{entry['name']}")


def merged(listings: list[tuple[str, dict]], path: str) -> dict:
    """Merge the listings that share one native file into one.

    Args:
        listings: (runtime, rewritten listing) pairs in entry order.
        path: The shared listing path, for the message.

    Returns:
        The first listing with every runtime's entries.

    Raises:
        ReleaseError: Listings differ in a field other than `plugins`, or two entries share a name.
    """
    base = dict(listings[0][1])
    entries = list(base["plugins"])
    for runtime, listing in listings[1:]:
        if {k: v for k, v in listing.items() if k != "plugins"} != {k: v for k, v in base.items() if k != "plugins"}:
            msg = f"{path}: the {runtime} listing differs from {listings[0][0]} outside its plugins"
            raise build_release.ReleaseError(msg)
        entries += listing["plugins"]
    names = [entry.get("name") for entry in entries]
    if len(set(names)) != len(names):
        msg = f"{path}: plugin names {names} are not distinct"
        raise build_release.ReleaseError(msg)
    return base | {"plugins": entries}


def combine(out: Path, dest: Path) -> None:
    """Build the combined marketplace tree from a package output tree.

    Args:
        out: The `--out` directory of `cli.py package --runtime all --marketplace NAME`.
        dest: The directory to create; it must not exist.

    Raises:
        ReleaseError: A runtime has no layout entry, lacks its listing or has an unexpected listing entry, or
            the shared listing cannot be merged. `check_tree` validates the result.
    """
    by_path: dict[str, list[tuple[str, dict]]] = {}
    roots = build_release.plugin_roots(out)
    for runtime, _ in roots:
        if runtime not in MANIFESTS:
            msg = f"runtime {runtime!r} has no marketplace layout; add it to scripts/marketplace_layout.py"
            raise build_release.ReleaseError(msg)
        if runtime not in LISTINGS:
            continue
        if not (out / runtime / LISTINGS[runtime]).is_file():
            msg = f"{out / runtime} has no marketplace listing; package with --marketplace NAME"
            raise build_release.ReleaseError(msg)
        listing = read_json(out / runtime / LISTINGS[runtime], f"{runtime} marketplace listing")
        entries = [retargeted(entry, runtime) for entry in listing_entries(listing, out / runtime)]
        by_path.setdefault(LISTINGS[runtime], []).append((runtime, listing | {"plugins": entries}))
    dest.mkdir(parents=True)
    for runtime, root in roots:
        target = dest / build_release.PLUGINS_DIR / runtime / root.name
        shutil.copytree(root, target, ignore=shutil.ignore_patterns(*build_release.SKIPPED))
    for path, listings in by_path.items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dump_json(merged(listings, path)))


def packages(tree: Path) -> dict[str, Path]:
    """Find the package directory of every runtime in a combined tree.

    Args:
        tree: The combined marketplace tree.

    Returns:
        The package directory by runtime, in layout order.

    Raises:
        ReleaseError: A runtime without layout entry or package, or a runtime directory that does not
            hold exactly one package.
    """
    base = tree / build_release.PLUGINS_DIR
    found = {}
    for directory in sorted(base.glob("*")) if base.is_dir() else []:
        if directory.name not in MANIFESTS:
            msg = f"unlisted package directory {directory.relative_to(tree)}: unknown runtime"
            raise build_release.ReleaseError(msg)
        children = sorted(path for path in directory.iterdir() if path.is_dir())
        if len(children) != 1:
            msg = f"{directory.relative_to(tree)} holds {len(children)} packages, expected exactly one"
            raise build_release.ReleaseError(msg)
        found[directory.name] = children[0]
    missing = [runtime for runtime in MANIFESTS if runtime not in found]
    if missing:
        msg = f"tree has no package for {', '.join(missing)}"
        raise build_release.ReleaseError(msg)
    return {runtime: found[runtime] for runtime in MANIFESTS}


def check_package(tree: Path, runtime: str, root: Path, version: str) -> None:
    """Check that a package's manifest names the directory it is in and the release version.

    Args:
        tree: The combined tree.
        runtime: The package's runtime.
        root: The package directory.
        version: The release version.

    Raises:
        ReleaseError: The manifest is unreadable or has another name or version.
    """
    manifest = read_json(root / MANIFESTS[runtime], f"{runtime} plugin manifest")
    if manifest.get("name") != root.name or manifest.get("version") != version:
        msg = (
            f"{root.relative_to(tree)}: manifest name {manifest.get('name')!r} version {manifest.get('version')!r} "
            f"is not {root.name!r} {version!r}"
        )
        raise build_release.ReleaseError(msg)


def check_listing(tree: Path, path: str, found: dict[str, Path], version: str) -> str:
    """Check one native listing against the packages of the runtimes that own it.

    Args:
        tree: The combined tree.
        path: The listing path relative to the tree.
        found: The package directory by runtime.
        version: The release version.

    Returns:
        The marketplace name.

    Raises:
        ReleaseError: The listing is unreadable, two entries share a name, or its entries are not exactly
            the owners' packages in layout order (so Codex precedes Genie), each with the package's name,
            version and source.
    """
    document = read_json(tree / path, "marketplace listing")
    entries = listing_entries(document, tree / path)
    owners = [runtime for runtime, listed in LISTINGS.items() if listed == path]
    if len(entries) != len(owners):
        msg = f"{path}: lists {len(entries)} plugins, expected {len(owners)} ({', '.join(owners)})"
        raise build_release.ReleaseError(msg)
    names = [entry.get("name") for entry in entries]
    if len(set(names)) != len(names):
        msg = f"{path}: plugin names {names} are not distinct"
        raise build_release.ReleaseError(msg)
    for runtime, entry in zip(owners, entries, strict=True):
        root = found[runtime]
        source = f"./{root.relative_to(tree).as_posix()}"
        if (entry.get("name"), entry_source(entry), entry.get("version")) != (root.name, source, version):
            msg = f"{path}: the {runtime} entry must be {root.name!r} at {source!r} version {version!r}"
            raise build_release.ReleaseError(msg)
    name = document.get("name")
    if not isinstance(name, str) or not name:
        msg = f"{path}: no marketplace name"
        raise build_release.ReleaseError(msg)
    return name


def check_tree(tree: Path, version: str) -> None:
    """Validate a combined marketplace tree.

    Every package's manifest has the name of its directory and the release version. Every native listing exists at
    its path, names one marketplace and lists exactly its runtimes' packages at `plugins/<runtime>/<plugin>`. No
    package is of an unknown runtime, and every package carries one clean build identity of the version
    whose provenance is git or declared.

    Args:
        tree: The combined marketplace tree.
        version: The release version.

    Raises:
        ReleaseError: Any of the above does not hold.
    """
    found = packages(tree)
    for runtime, root in found.items():
        check_package(tree, runtime, root, version)
    names = {check_listing(tree, path, found, version) for path in dict.fromkeys(LISTINGS.values())}
    if len(names) > 1:
        msg = f"listings name different marketplaces: {sorted(names)}"
        raise build_release.ReleaseError(msg)
    roots = list(found.items())
    build_release.check_identities(roots, version)
    for runtime, root in roots:
        provenance = build_release.read_identity(root).get("provenance")
        if provenance not in PROVENANCES:
            msg = f"{root / build_release.BUILD_INFO}: provenance {provenance!r} of {runtime} is not git or declared"
            raise build_release.ReleaseError(msg)
