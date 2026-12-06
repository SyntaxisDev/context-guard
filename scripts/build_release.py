#!/usr/bin/env python3
"""Turn a `cli.py package --runtime all --marketplace NAME --out DIR` tree into GitHub release artifacts.

Per runtime, `DIR/<runtime>/plugins/<plugin>` becomes `DIR/context-guard-<runtime>-<version>.zip` with
the plugin root at the zip root (Claude CoWork uploads need the manifest directory there). One
`DIR/context-guard-marketplace-<version>.zip` holds the combined marketplace tree built from the same
package directories (`marketplace_layout.py`): every runtime's native listing plus
`plugins/<runtime>/<plugin>`, for `<runtime> plugin marketplace add <dir>`. `DIR/SHA256SUMS` lists
every zip. Entries are sorted and carry a fixed timestamp, so the same tree zips to the same bytes.
`--tag` first checks that a release tag is `v` followed by `project.version`.
Before writing anything, every plugin's `build-info.json` must name the project version and one
clean, known commit shared by all runtimes, and the combined tree must pass `check_tree`.
"""

import argparse
import hashlib
import importlib
import json
import re
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PREFIX = "context-guard"
MARKETPLACE_ASSET = "marketplace"
PLUGINS_DIR = "plugins"
CHECKSUMS = "SHA256SUMS"
BUILD_INFO = "build-info.json"
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
SKIPPED = ("__pycache__", ".DS_Store")


class ReleaseError(Exception):
    """A release that cannot be built; main prints it and exits 1."""


def project_version(root: Path) -> str:
    """Read `project.version` from a checkout's pyproject.toml.

    Args:
        root: The source checkout.

    Returns:
        The version string.

    Raises:
        ReleaseError: The file is unreadable or has no string version.
    """
    try:
        version = tomllib.loads((root / "pyproject.toml").read_text()).get("project", {}).get("version")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        msg = f"cannot read {root / 'pyproject.toml'}: {exc}"
        raise ReleaseError(msg) from exc
    if not isinstance(version, str):
        msg = "pyproject.toml has no project.version"
        raise ReleaseError(msg)
    return version


def check_tag(tag: str, version: str) -> None:
    """Check that a release tag names the project version.

    Args:
        tag: The git tag, e.g. `v0.1.0`.
        version: The project version.

    Raises:
        ReleaseError: The tag is not `v<version>`.
    """
    if tag != f"v{version}":
        msg = f"tag {tag!r} does not match project.version {version!r}; expected 'v{version}'"
        raise ReleaseError(msg)


def plugin_roots(out: Path) -> list[tuple[str, Path]]:
    """Find every packaged plugin in a package output tree.

    Args:
        out: The `--out` directory of `cli.py package`.

    Returns:
        (runtime, plugin root) pairs sorted by runtime, then plugin name.

    Raises:
        ReleaseError: The tree holds no packaged plugin.
    """
    found = sorted((path.parent.parent.name, path) for path in out.glob(f"*/{PLUGINS_DIR}/*") if path.is_dir())
    if not found:
        msg = f"{out} holds no <runtime>/{PLUGINS_DIR}/<plugin>; run cli.py package --runtime all --out {out}"
        raise ReleaseError(msg)
    return found


def read_identity(root: Path) -> dict:
    """Read a packaged plugin's build identity.

    Args:
        root: The plugin directory.

    Returns:
        The identity object.

    Raises:
        ReleaseError: BUILD_INFO is missing, unreadable or not a JSON object.
    """
    path = root / BUILD_INFO
    try:
        identity = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        msg = f"cannot read {path}; repackage with cli.py package: {exc}"
        raise ReleaseError(msg) from exc
    if not isinstance(identity, dict):
        msg = f"{path} is not a build identity object"
        raise ReleaseError(msg)
    return identity


def check_identities(roots: list[tuple[str, Path]], version: str) -> None:
    """Check that every plugin was packaged from one clean, known commit of this version.

    An unreadable identity raises ReleaseError through `read_identity`.

    Args:
        roots: (runtime, plugin root) pairs.
        version: The project version.

    Raises:
        ReleaseError: An identity has another version, no full commit hash or a dirty flag other than false,
            or the plugins name different commits.
    """
    commits = {}
    for runtime, root in roots:
        identity = read_identity(root)
        if identity.get("version") != version:
            msg = f"{root / BUILD_INFO}: version {identity.get('version')!r} is not project.version {version!r}"
            raise ReleaseError(msg)
        commit = identity.get("commit")
        if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
            msg = f"{root / BUILD_INFO}: no full commit hash; package from a git checkout or with --source-revision"
            raise ReleaseError(msg)
        if identity.get("dirty") is not False:
            msg = f"{root / BUILD_INFO}: dirty is {identity.get('dirty')!r}; package from a clean checkout"
            raise ReleaseError(msg)
        commits[f"{runtime}/{root.name}"] = commit
    if len(set(commits.values())) > 1:
        listed = ", ".join(f"{plugin} {commit[:8]}" for plugin, commit in commits.items())
        msg = f"plugins were packaged from different commits: {listed}"
        raise ReleaseError(msg)


def write_zip(root: Path, target: Path) -> None:
    """Zip a plugin directory deterministically with its root as the zip root.

    Args:
        root: The plugin directory.
        target: The zip file to write; replaced when it exists.
    """
    files = sorted(
        p for p in root.rglob("*") if p.is_file() and not any(part in SKIPPED for part in p.relative_to(root).parts)
    )
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            info = zipfile.ZipInfo(path.relative_to(root).as_posix(), ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, path.read_bytes())


def checksums(paths: list[Path]) -> str:
    """Render a `sha256sum`-compatible checksum list.

    Args:
        paths: The files to list, by name only.

    Returns:
        One `<sha256>  <name>` line per file.
    """
    return "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in paths)


def asset_name(kind: str, version: str) -> str:
    """Name a release zip.

    Args:
        kind: A runtime for its plugin zip, or `MARKETPLACE_ASSET` for the combined marketplace zip.
        version: The project version.

    Returns:
        `context-guard-<kind>-<version>.zip`.
    """
    return f"{PREFIX}-{kind}-{version}.zip"


def build(out: Path, version: str) -> list[Path]:
    """Zip every packaged plugin and the combined marketplace tree in `out` and write the checksum list.

    Args:
        out: The package output tree; the zips and SHA256SUMS are written into it.
        version: The project version used in the zip names.

    Returns:
        Per runtime the plugin zip, then the combined marketplace zip, then the checksum file. A tree
        without plugins, listings or a clean shared build identity raises ReleaseError through
        `plugin_roots`, `check_identities` or the layout's `combine` and `check_tree` before anything
        is written.
    """
    layout = importlib.import_module("scripts.marketplace_layout")
    roots = plugin_roots(out)
    check_identities(roots, version)
    zips = []
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / MARKETPLACE_ASSET
        layout.combine(out, tree)
        layout.check_tree(tree, version)
        for runtime, root in roots:
            target = out / asset_name(runtime, version)
            write_zip(root, target)
            zips.append(target)
        combined = out / asset_name(MARKETPLACE_ASSET, version)
        write_zip(tree, combined)
        zips.append(combined)
    sums = out / CHECKSUMS
    sums.write_text(checksums(zips))
    return [*zips, sums]


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Check the release tag and build the artifacts, printing each artifact path.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.
        root: The source checkout whose pyproject.toml holds the version.

    Returns:
        0 on success, 1 when the tag does not match or the release cannot be built.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="package output tree to zip (cli.py package --marketplace --out)")
    parser.add_argument("--tag", help="release tag that must equal v<project.version>")
    args = parser.parse_args(argv)
    if args.out is None and args.tag is None:
        parser.error("give --out, --tag or both")
    try:
        version = project_version(root)
        if args.tag is not None:
            check_tag(args.tag, version)
        artifacts = build(args.out, version) if args.out is not None else []
    except (ReleaseError, OSError) as exc:
        print(f"build_release: {exc}", file=sys.stderr)
        return 1
    for path in artifacts:
        print(path)
    return 0


if __name__ == "__main__":
    # Run the importable module so the layout helpers raise the ReleaseError that `main` catches.
    sys.exit(importlib.import_module("scripts.build_release").main())
