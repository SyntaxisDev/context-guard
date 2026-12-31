"""Behaviours, cases and targets as data, and the selection of cases for a question."""

import hashlib
import importlib.util
import json
import re
import subprocess
import tomllib
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from evidence import EXITED, INCOMPLETE, OUTCOMES, Evidence, Finding, read_tree

ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT.parent
SHIPPED_TEXT = "content"
HEADING = re.compile(r"^#{1,6} +(.+?) *$")
FENCE = "```"


class CatalogError(ValueError):
    """The catalogue or a selection is not usable."""


@dataclass(frozen=True)
class Behaviour:
    """Something the shipped guidance asks of an agent.

    Args:
        id: Its name.
        capability: The shipped capability it belongs to.
        statement: What an agent does, in observable terms.
        guidance: The shipped sections that ask for it, as `path#heading`.
        gap: Why no case covers it, or empty.
    """

    id: str
    capability: str
    statement: str
    guidance: tuple[str, ...]
    gap: str = ""


@dataclass(frozen=True)
class Target:
    """Where a runtime's model requests go.

    Args:
        name: Its name.
        base_url: An endpoint that serves the runtime's own protocol.
        model: The model name the endpoint expects.
        context_window: Tokens the endpoint really accepts.
        paid: Whether requests cost money.
        parallel: Runs the endpoint can serve at once.
        key_env: Environment variable that holds the credential, or empty.
        extra_body: Fields added to every request, such as provider routing.
        basic_messages: Whether the endpoint lacks the newer parts of the protocol: system messages inside the
            conversation, where a runtime can put skills and environment, and references to deferred tools.
    """

    name: str
    base_url: str
    model: str
    context_window: int
    paid: bool
    parallel: int = 1
    key_env: str = ""
    extra_body: dict[str, Any] | None = None
    basic_messages: bool = False


@dataclass(frozen=True)
class Case:
    """One task for an agent and the way to judge the result.

    Args:
        directory: Where its files are.
        behaviours: The behaviours it gives an opportunity to observe.
        project: Name of the workspace directory, visible to the agent.
        seconds: Time limit.
        requests: Limit on model requests, including those of subagents.
        prompt: The user's message.
        files: The workspace at the start.
        previous: Files that differ in the commit before the last, by path.
        commits: Messages of the workspace's one or two commits.
    """

    directory: Path
    behaviours: tuple[str, ...]
    project: str
    seconds: int
    requests: int
    prompt: str
    files: dict[str, str]
    previous: dict[str, str]
    commits: tuple[str, ...]

    @property
    def id(self) -> str:
        """The case's name."""
        return self.directory.name

    @property
    def rubric(self) -> str:
        """What a person judges, or an empty string when the check decides alone."""
        path = self.directory / "rubric.md"
        return path.read_text() if path.exists() else ""

    @property
    def digest(self) -> str:
        """Digest of everything a run depends on, so evidence of an older case is recognized."""
        inputs = [self.project, self.seconds, self.requests, self.prompt, self.files, self.previous, self.commits]
        return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]

    @classmethod
    def load(cls, directory: Path) -> Self:
        """Read a case directory.

        Args:
            directory: A directory with `case.toml`, `prompt.md`, `files/` and `check.py`.

        Returns:
            The case.
        """
        data = tomllib.loads((directory / "case.toml").read_text())
        return cls(
            directory=directory,
            behaviours=tuple(data["behaviours"]),
            project=data["project"],
            seconds=data["seconds"],
            requests=data["requests"],
            prompt=(directory / "prompt.md").read_text().strip(),
            files=read_tree(directory / "files"),
            previous=read_tree(directory / "previous") if (directory / "previous").exists() else {},
            commits=tuple(data["commits"]),
        )

    def evidence(self, **result: Any) -> Evidence:  # noqa: ANN401
        """Record a run of this case.

        Args:
            result: The fields of `Evidence` other than the case and its start.

        Returns:
            The evidence, tied to the case's current inputs.
        """
        return Evidence(case_id=self.id, case_digest=self.digest, before=self.files, **result)

    def examples(self) -> dict[str, tuple[str, Evidence]]:
        """Read the hand-written results that show what the check accepts and rejects.

        Returns:
            Expected outcome and evidence by name.

        Raises:
            CatalogError: If an example edits text that the workspace does not contain.
        """
        found = {}
        for path in sorted((self.directory / "calibration").glob("*.toml")):
            data = tomllib.loads(path.read_text())
            files = {**self.files, **data.get("files", {})}
            for name, edits in data.get("replace", {}).items():
                for old, new in edits.items():
                    if old not in files.get(name, ""):
                        msg = f"{self.id}/{path.stem}: {name} does not contain {old!r}"
                        raise CatalogError(msg)
                    files[name] = files[name].replace(old, new)
            fields = {key: data[key] for key in ("answer", "briefs", "actions", "stop") if key in data}
            found[path.stem] = (data["expect"], self.evidence(files=files, **fields))
        return found

    def judge(self, run: Evidence) -> Finding:
        """Apply the case's check to the evidence of a run.

        Args:
            run: The evidence.

        Returns:
            The finding; a run stopped at a limit is incomplete whatever it did until then.

        Raises:
            CatalogError: If the check returns an unknown outcome.
        """
        if run.stop != EXITED:
            return Finding(INCOMPLETE, f"stopped at the {run.stop}")
        spec = importlib.util.spec_from_file_location(f"check_{self.id.replace('-', '_')}", self.directory / "check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        check: Callable[[Evidence], Finding] = module.check
        finding = check(run)
        if finding.outcome not in OUTCOMES:
            msg = f"{self.id}: unknown outcome {finding.outcome!r}"
            raise CatalogError(msg)
        return finding


@dataclass(frozen=True)
class Catalog:
    """Everything that can be selected.

    Args:
        behaviours: Behaviours by id.
        cases: Cases by id.
        targets: Targets by name.
    """

    behaviours: dict[str, Behaviour]
    cases: dict[str, Case]
    targets: dict[str, Target]


@dataclass(frozen=True)
class Selection:
    """The answer to "what should run for this question".

    Args:
        cases: Why each selected case was selected, by case id.
        gaps: What the question touches that no selected case can answer.
    """

    cases: dict[str, list[str]]
    gaps: list[str]


def load(root: Path = ROOT) -> Catalog:
    """Read the catalogue.

    Args:
        root: The directory that holds it.

    Returns:
        The catalogue, unchecked; see `problems`.
    """
    entries = tomllib.loads((root / "behaviours.toml").read_text())["behaviour"]
    targets = tomllib.loads((root / "targets.toml").read_text())
    return Catalog(
        behaviours={entry["id"]: Behaviour(**{**entry, "guidance": tuple(entry["guidance"])}) for entry in entries},
        cases={path.parent.name: Case.load(path.parent) for path in sorted(root.glob("cases/*/case.toml"))},
        targets={name: Target(name=name, **data) for name, data in targets.items()},
    )


def sections(text: str) -> dict[str, str]:
    """Split Markdown into its sections.

    Args:
        text: The document.

    Returns:
        The text directly below each heading; text above the first one is under an empty heading.
    """
    found, heading, fenced = {"": ""}, "", False
    for line in text.splitlines():
        fenced ^= line.startswith(FENCE)
        if not fenced and (match := HEADING.match(line)):
            heading = match.group(1)
            found.setdefault(heading, "")
        else:
            found[heading] += line + "\n"
    return found


def problems(catalog: Catalog, repository: Path = REPOSITORY) -> list[str]:
    """Find references that lead nowhere.

    Args:
        catalog: The catalogue.
        repository: The checkout that holds the shipped text.

    Returns:
        One line per broken guidance link, unknown behaviour and unexplained gap.
    """
    found = []
    covered = {name for case in catalog.cases.values() for name in case.behaviours}
    for behaviour in catalog.behaviours.values():
        for link in behaviour.guidance:
            path, _, heading = link.partition("#")
            source = repository / path
            if not source.is_file():
                found.append(f"{behaviour.id}: no shipped file {path}")
            elif heading not in sections(source.read_text()):
                found.append(f"{behaviour.id}: {path} has no section {heading!r}")
        if behaviour.id in covered and behaviour.gap:
            found.append(f"{behaviour.id}: has a case and a stated gap")
        if behaviour.id not in covered and not behaviour.gap:
            found.append(f"{behaviour.id}: has neither a case nor a stated gap")
    found.extend(f"unknown behaviour {name!r} in a case" for name in sorted(covered - catalog.behaviours.keys()))
    return found


def _git(repository: Path, *args: str) -> str:
    """Run a read-only git command.

    Args:
        repository: The checkout.
        args: The command.

    Returns:
        Its output.

    Raises:
        CatalogError: If git fails, for example for an unknown revision.
    """
    argv = ["git", "-C", str(repository), *args]
    result = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
    if result.returncode:
        msg = result.stderr.strip()
        raise CatalogError(msg)
    return result.stdout


def changed_since(revision: str, repository: Path = REPOSITORY) -> set[str]:
    """List what differs between a revision and the working tree.

    Args:
        revision: Where the change started, such as `origin/main`.
        repository: The checkout.

    Returns:
        Changed files, and `path#heading` for each changed section of shipped text.
    """
    base = _git(repository, "merge-base", revision, "HEAD").strip()
    names = _git(repository, "diff", "--name-only", "--no-renames", base).splitlines()
    names += _git(repository, "ls-files", "--others", "--exclude-standard").splitlines()
    at_base = set(_git(repository, "ls-tree", "-r", "--name-only", base).splitlines())
    changed = set(names)
    for name in names:
        if not name.startswith(f"{SHIPPED_TEXT}/") or not name.endswith(".md"):
            continue
        path = repository / name
        old = sections(_git(repository, "show", f"{base}:{name}")) if name in at_base else {}
        new = sections(path.read_text()) if path.is_file() else {}
        changed |= {f"{name}#{heading}" for heading in old.keys() | new.keys() if old.get(heading) != new.get(heading)}
    return changed


def _narrow(kind: str, wanted: Collection[str], known: Collection[str]) -> None:
    """Refuse a filter value that names nothing.

    Args:
        kind: What the filter selects.
        wanted: The requested values.
        known: The values that exist.

    Raises:
        CatalogError: If a value is unknown.
    """
    if unknown := sorted(set(wanted) - set(known)):
        msg = f"unknown {kind}: {', '.join(unknown)} (known: {', '.join(sorted(known))})"
        raise CatalogError(msg)


def _reasons(
    catalog: Catalog,
    case: Case,
    behaviours: Collection[str],
    capabilities: Collection[str],
    changed: Collection[str] | None,
) -> list[str] | None:
    """Explain why a case belongs to a selection.

    Args:
        catalog: The catalogue.
        case: The case.
        behaviours: Wanted behaviours, or empty.
        capabilities: Wanted capabilities, or empty.
        changed: The change to answer for, or None.

    Returns:
        The reasons, or None when a filter excludes the case.
    """
    reasons = []
    owned = [catalog.behaviours[name] for name in case.behaviours]
    if behaviours:
        reasons.append([f"behaviour {item.id}" for item in owned if item.id in behaviours])
    if capabilities:
        reasons.append([f"capability {item.capability}" for item in owned if item.capability in capabilities])
    if changed is not None:
        links = {link for item in owned for link in item.guidance if link in changed}
        here = f"evals/cases/{case.id}/"
        inputs = ["the case itself changed"] if any(name.startswith(here) for name in changed) else []
        reasons.append([f"{link} changed" for link in sorted(links)] + inputs)
    if not all(reasons):
        return None
    return sorted({reason for group in reasons for reason in group}) or ["selected"]


def select(
    catalog: Catalog,
    *,
    cases: Collection[str] = (),
    behaviours: Collection[str] = (),
    capabilities: Collection[str] = (),
    changed: Collection[str] | None = None,
) -> Selection:
    """Choose cases. Values of one filter widen the selection, and different filters narrow it.

    Args:
        catalog: The catalogue.
        cases: Wanted case ids, or empty for all.
        behaviours: Wanted behaviours, or empty for all.
        capabilities: Wanted capabilities, or empty for all.
        changed: The result of `changed_since`, or None.

    Returns:
        The selected cases, which may be none for a change, and the gaps.

    Raises:
        CatalogError: If a filter names nothing, or filters other than a change exclude every case.
    """
    _narrow("case", cases, catalog.cases)
    _narrow("behaviour", behaviours, catalog.behaviours)
    _narrow("capability", capabilities, {item.capability for item in catalog.behaviours.values()})
    chosen = {}
    for case in catalog.cases.values():
        if cases and case.id not in cases:
            continue
        reasons = _reasons(catalog, case, behaviours, capabilities, changed)
        if reasons is not None:
            chosen[case.id] = reasons
    gaps = [
        f"{item.id} ({item.capability}): {item.gap}"
        for item in catalog.behaviours.values()
        if item.gap
        and (not behaviours or item.id in behaviours)
        and (not capabilities or item.capability in capabilities)
        and (changed is None or changed & set(item.guidance))
    ]
    if changed is not None:
        linked = {link for item in catalog.behaviours.values() for link in item.guidance}
        text = {name for name in changed if name.startswith(f"{SHIPPED_TEXT}/") and "#" in name}
        gaps += [f"{name}: changed, and no behaviour links to it" for name in sorted(text - linked)]
    elif not chosen:
        msg = "the filters exclude every case" + "".join(f"\n  gap: {gap}" for gap in gaps)
        raise CatalogError(msg)
    return Selection(chosen, gaps)
