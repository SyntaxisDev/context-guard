# Distribution

context-guard ships two ways: the script installer writes native files into a runtime home,
and `cli.py package` renders a self-contained plugin for runtimes that load plugins. Both
render the same `content/` through the same adapter mapping. Tagged releases attach the built
plugins to the GitHub release; no built plugin is committed to the repository.

| path                                      | for                                                                     | what it writes                                                                                                                                                   |
| ----------------------------------------- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cli.py install --runtime <rt>`           | Cursor, Codex, Genie, Claude Code CLI, Copilot CLI                                   | Kit at `~/.context-guard/kit` with a venv, native rules/agents/skills, hook registrations merged into the runtime settings, an install manifest. See the README. |
| `cli.py package --runtime <rt> --out DIR` | Runtimes with a plugin spec: Claude Code and CoWork, Cursor, Codex, Genie, Copilot CLI | `DIR/<rt>/plugins/context-guard/`: vendored code, `LICENSE`, `NOTICE`, launcher, plugin manifest, hooks (not Cursor), agents, skills, policy. Nothing outside `DIR`. |
| `... --marketplace NAME`                  | Sharing through a marketplace repo                                      | Also the runtime's marketplace listing under `DIR/<rt>/` (Claude: `.claude-plugin/marketplace.json`) listing the plugin at `./plugins/context-guard`.           |
| GitHub release assets                     | Users who do not clone the repository                                   | Per runtime a plugin zip (plugin root at the zip root) and a marketplace zip (listing + `plugins/`), plus `SHA256SUMS`. See Releases.                            |

Use one path per runtime: the installed hooks and the plugin hooks would both fire.

Some plugin features need one extra command, run by the user through the packaged launcher,
because the runtime cannot load them from a plugin: Codex and Genie role agents
(`adapters/<rt>/agents.py`, see [codex.md](codex.md#installing-the-plugin) and
[genie.md](genie.md#plugin)), handoff write access for Codex, Genie and Claude Code
(`adapters/<rt>/access.py`, see [codex.md](codex.md#handoff-write-access),
[genie.md](genie.md#handoff-write-access) and [claude.md](claude.md#handoff-write-access)) and Cursor hooks
(`adapters/cursor/hooks_install.py`, see [cursor.md](cursor.md#registering-the-hooks); the Cursor
app runs plugin hooks only with Third-Party Imports on, so the Cursor plugin ships none). Each
keeps its own install manifest and reverses cleanly. Install, verification, update and removal
steps per runtime are on the runtime pages ([claude.md](claude.md#plugin) for Claude).

## Package command

```sh
uv run --python 3.14 python cli.py package --runtime <rt|all> --out dist [--marketplace NAME] \
    [--set section.key=value ...] [--dry-run]
```

- Each runtime renders into its own `DIR/<rt>/`, so `--runtime all` builds every package side by
  side. `all` packages each runtime that has `adapters/<rt>/plugin.py` and prints a one-line note
  for the others; naming a runtime without a plugin spec is an error.
- The version is `project.version` from `pyproject.toml`, and every package records its build
  identity in `build-info.json`; see [Versions and build identity](#versions-and-build-identity).
  `--source-revision COMMIT` declares the revision of a source tree without Git metadata.
- Every package carries the repository's `LICENSE` and `NOTICE`; packaging fails when either is missing.
- An existing `marketplace.json` is merged: only the entry named like this plugin is replaced,
  other plugins' entries and the listing's own fields are kept. A file that is not a JSON object
  with a `plugins` list is an error and nothing is written.
- `--set` values are validated like the installer's and baked into the package's
  `adapters/<rt>/config.json`; they are never written to a user config. Precedence inside a
  package is therefore: shipped defaults, adapter config with baked values, the user's
  `~/.context-guard/config.json`, then `CONTEXT_GUARD_<SECTION>_<KEY>` environment variables.
- Rendering fails closed: unfilled `{{token}}`s, paths escaping the plugin root, rendered files
  that would replace vendored code, or a hook command naming a package file that is not rendered.
- Writing replaces a previous package of the same plugin wholesale (staged, then renamed); any
  other directory at the target is an error. `--dry-run` renders and validates without writing.

Try a package without touching your configuration:

```sh
claude --plugin-dir dist/claude/plugins/context-guard
claude plugin validate dist/claude/plugins/context-guard
claude plugin marketplace add ./dist/claude        # when built with --marketplace
```

Copilot packages use `.github/plugin/plugin.json`, flat native hook handlers and
`.github/plugin/marketplace.json` for local catalogues. Packaged roles need an explicit,
reversible per-profile preference setup for effort/context pins; see
[Copilot packaging](copilot.md#plugin-package). This helper never registers duplicate hooks
or changes trust. Releases attach the Copilot plugin and marketplace zips like every other runtime's.

## Versions and build identity

`project.version` in `pyproject.toml` is the only authored version. Every plugin manifest and
every runtime's marketplace entry copy it, and the script installer records it in the kit manifest.
The manifest version is the one runtimes install: with local marketplaces, Claude Code, Codex,
Genie and Copilot CLI accepted the entry `version` and installed the manifest's (Claude Code
warns when they differ). Cursor's use of the entry is unobserved. The listings carry no
marketplace-level version. Versions follow semantic versioning within `0.x`:

- The minor version increments for a breaking change to a compatibility contract or a significant
  new capability. The contracts are user configuration keys and their precedence, the handoff
  format and location, install manifests (an older install must still uninstall cleanly),
  registered hook commands, and plugin and marketplace names.
- The patch version increments for every other change to shipped files: compatible corrections,
  incremental improvements and new compatible features.
- The major version changes only by deliberate release intent.
- Every published release has its own version; a published version is never reused or rebuilt
  with different contents. A change that ships nothing, such as contributor documentation, tests
  or CI alone, does not need a release. Shipped principles, skills, policies and roles in
  `content/` are product content, so changing them is a shipped change.

### Release intent

Release intent is declared with [Conventional Commits](https://www.conventionalcommits.org/)
headers, `<type>[(scope)][!]: <subject>`, on every commit that reaches `main` (pull requests are
rebase-merged, so each commit counts) and on the pull request title (the commit of a squash merge):

| type                                             | changes                   | release         |
| ------------------------------------------------ | ------------------------- | --------------- |
| `feat`, `fix`, `perf`, `refactor`, `revert`      | at least one shipped file | patch           |
| any type with `!` or a `BREAKING CHANGE:` footer | at least one shipped file | minor below 1.0 |
| `docs`, `test`, `ci`, `build`, `chore`, `style`  | no shipped file           | none            |

Shipped files are the shipped inputs above except `pyproject.toml`, whose only shipped field is the
version the release tooling writes. `scripts/check_release_intent.py` enforces the table on every
pull request (the `release-intent` workflow) and runs locally:

```sh
uv run --python 3.14 python scripts/check_release_intent.py --range origin/main..HEAD --title "<PR title>"
```

A significant capability, or a major version, is requested with a `Release-As: <version>` footer
on a releasing commit (`feat` or `fix`); Release Please takes the newest such footer since the last
release. Below 1.0 a breaking change proposes the next minor version; from 1.0 Release Please
proposes a major version for it, and merging the release pull request is the deliberate decision.
A stacked pull request is checked against its own base, so each layer's commits are checked once.

Runtimes that key plugin caches on the version (Claude Code, for one) cannot tell two builds with
the same version apart, so a changed build reaches them only under a new version or by reinstalling.

The revision is recorded separately from the version, so local development builds may keep the
current version. Each plugin root holds `build-info.json`, and the kit install manifest carries the
same fields beside its `source` path:

```json
{
  "version": "0.1.0",
  "commit": "<40-character commit hash>",
  "dirty": false,
  "provenance": "git"
}
```

| `provenance` | when                                                                     | `commit`            | `dirty`                                                       |
| ------------ | ------------------------------------------------------------------------ | ------------------- | ------------------------------------------------------------- |
| `git`        | the source is the top level of a Git work tree and `git` answers in time | `HEAD`              | whether shipped inputs differ from `HEAD`                     |
| `declared`   | no Git metadata, and `--source-revision` names the commit                | the declared commit | `false`: the declaration states the files are that commit's   |
| `none`       | neither                                                                  | `null`              | `null`                                                        |

Shipped inputs are `core/`, `content/`, `adapters/`, `cli.py`, `pyproject.toml`, `LICENSE` and
`NOTICE`, minus the files packaging skips: `tests/` directories, `__pycache__`, bytecode and every
hidden (dot-prefixed) file or directory, such as `.venv`, `.pytest_cache` or `.DS_Store`, which are
local development state.
A shipped input that is modified, staged, deleted, untracked or Git-ignored makes the build dirty,
because packaging copies ignored files too; changes elsewhere, such as documentation, leave a build
clean. A source extracted inside another repository is not that repository's work tree and never
takes its commit; inherited `GIT_DIR`-style variables are ignored. A dirty build's commit names its base revision, not its exact contents. In a Git
work tree a declared revision must equal `HEAD`, otherwise packaging fails; a source with Git
metadata that `git` cannot read refuses a declared revision, and a malformed revision is rejected. context-guard never derives a revision from anything else. `build-info.json` holds no timestamp, so the same source packages to
the same bytes.

To package an extracted source archive, which has no Git metadata, declare the commit it was
archived from:

```sh
uv run --python 3.14 python cli.py package --runtime all --marketplace context-guard --out dist \
    --source-revision <full commit hash>
```

`cli.py status` reports the kit's version, commit and clean, dirty or unknown state. A plugin's
identity is the `build-info.json` in its installed root (the runtime pages give each root).

## Releases

Releases are automated by [Release Please](https://github.com/googleapis/release-please)
(`release-please-config.json`, `.release-please-manifest.json`) in `.github/workflows/release.yml`,
which runs on every push to `main`:

1. **Version allocation.** Release Please keeps one release pull request open that collects every
   releasing commit merged since the last release, so several pull requests can share a release.
   It proposes the next version by the [release intent](#release-intent) rules and writes it to
   `pyproject.toml`, the manifest and `CHANGELOG.md`; nothing else is versioned by hand. Commits
   that ship nothing open no release pull request. Because pull requests created with
   `GITHUB_TOKEN` start no workflow, the release workflow dispatches CI and the release-intent
   check onto the release branch.
2. **Release authorization.** Merging the release pull request makes Release Please create a
   draft GitHub release and the tag `v<version>` on that merge commit. The draft and its tag name
   the exact source revision; they publish nothing.
3. **Validation and build.** In the same run, keyed to that commit: the full CI workflow, then two
   independent clean checkouts of the commit each package every runtime and run
   `build_release.py --tag v<version>`, and the two `SHA256SUMS` must be byte-identical. Only the
   first build's assets are kept, as a workflow artifact. Validation jobs have read-only
   repository permission.
4. **Publication.** The `publish` job runs in the `release` environment, so it waits for a
   required reviewer's approval. It then runs `scripts/publish_check.py`: the assets must be
   exactly both zips for every packaged runtime plus `SHA256SUMS`, every checksum must match, every
   `build-info.json` in every zip must name the version, the authorized commit and `dirty: false`,
   and the release must still be a draft whose tag points at that commit. Only then are the assets
   attached and the draft published. Only this job can write releases.

Planning runs one at a time (`release-plan`) and so does publication (`release-publish`), without
cancelling a run in progress. A failure before publication leaves the draft unpublished; re-run
the failed jobs of the same workflow run, which rebuild the same commit to the same bytes. A
published release is never republished: the check refuses a release that is not a draft.

The same commands build the artifacts locally from a clean checkout:

```sh
uv run --python 3.14 python cli.py package --runtime all --marketplace context-guard --out dist
uv run --python 3.14 python scripts/build_release.py --out dist [--tag v<version>]
```

`build_release.py` writes two zips per runtime and `dist/SHA256SUMS` covering all of them:

- `context-guard-<rt>-<version>.zip`: `dist/<rt>/plugins/context-guard` with the plugin root at
  the zip root, because CoWork uploads need the manifest directory there. For CoWork upload,
  `claude --plugin-dir` and Cursor's local plugin directory.
- `context-guard-<rt>-marketplace-<version>.zip`: the whole `dist/<rt>/` tree, the marketplace
  listing plus `plugins/context-guard`, for `claude plugin marketplace add <dir>` and
  `codex plugin marketplace add <dir>`, `genie plugin marketplace add <dir>` and
  `copilot plugin marketplace add <dir>`. Codex and Genie cannot install a bare plugin directory.

Before writing anything, `build_release.py` rejects a tree packaged without `--marketplace` and
requires release builds to be clean and attributable: every plugin's `build-info.json` must exist,
name a commit, report `dirty: false` and the project version, and every plugin must share one commit.
Entries are sorted with a fixed timestamp and fixed modes, so the same tree zips to identical bytes,
and a clean checkout of one commit packages to the same tree.

Release assets guarantee: one version for every runtime, the commit they were built from in each
plugin's `build-info.json`, a reproducible build of that commit, and `SHA256SUMS` over every zip.
They are not signed or attested, and nothing here proves to a downloader who built them; the
release notes are the Release Please changelog for the version.

### Operator actions

- Review and merge the release pull request when a release is wanted; edit nothing in it by hand.
  To choose a version other than the proposal, merge a releasing commit with a `Release-As:`
  footer first. The first release is `0.2.0`.
- Approve the `publish` job of the release run after checking that its commit and version are the
  ones intended.
- If checks did not report on the release pull request, run the `ci` workflow on its branch from
  the Actions tab, or close and reopen the pull request.

### Required GitHub configuration

Repository settings the workflow depends on, configured by a repository administrator:

- Actions: workflow permissions may stay read-only by default (every job declares its own), and
  "Allow GitHub Actions to create and approve pull requests" must be enabled for the release pull
  request.
- An environment named `release` with required reviewers, deployment limited to `main`, and
  "Prevent self-review" where more than one maintainer exists.
- A ruleset for tags `v*` that blocks deletion and updates, and release immutability (Settings,
  Releases), so a published version's tag and assets cannot change.
- Branch protection for `main` requiring pull requests and the `ci` and `release-intent` checks.
  On the release pull request both come from the runs the release workflow dispatches.

## Claude plugin layout

| file                                         | role                                                                                                                                                                                                                                                                                                                                         |
| -------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `.claude-plugin/plugin.json`                 | `name`, `version`, `description`.                                                                                                                                                                                                                                                                                                            |
| `hooks/hooks.json`                           | `SessionStart`, `UserPromptSubmit`, `PostToolUse` (`*`), `Stop`, `PreCompact`, `PostCompact`, each `sh "${CLAUDE_PLUGIN_ROOT}/hooks/context-guard-hook" adapters/claude/hooks.py <event>`.                                                                                                                                                   |
| `hooks/context-guard-hook`                   | POSIX launcher, invoked through `sh` so a copy that lost its executable bit still runs. Not in `bin/`: claude.ai rejects uploaded plugins with a top-level `bin/`, which the CLI would add to `PATH`.                                                                                                                                        |
| `policy/context-guard.md`                    | Rendered policy. Plugins cannot ship rules files, so `hooks.py` reads this file at `SessionStart` (also after compaction, `source: compact`) and places it ahead of the handoff listing; an installed kit has no such file and uses its rules file. Role names are rendered as `context-guard:<role>`, the names Claude gives plugin agents. |
| `agents/<role>.md`, `skills/<name>/SKILL.md` | Rendered like the installer's. Claude namespaces each one: `context-guard:scout`, `context-guard:delegation`. The `install-context-guard` skill is not shipped: it drives the script installer, which a plugin user does not need.                                                                                                                  |
| `core/`, `content/`, `adapters/claude/`      | Vendored code; no tests, caches or venv.                                                                                                                                                                                                                                                                                                     |

The launcher resolves the package root from its own path, then finds Python 3.14+ with
`uv python find --system --no-project --no-python-downloads '>=3.14'`, else the first
`python3`, `python3.15` or `python3.14` that is new enough. Desktop hosts start hooks with a
minimal `PATH`, so it also searches `~/.local/bin`, `~/.cargo/bin`, `/opt/homebrew/bin` and
`/usr/local/bin` (replace the list with `CONTEXT_GUARD_SEARCH_PATH`). Probes never read the hook's
stdin. Without a usable interpreter it prints nothing and exits 0, so the runtime proceeds as if
no hook were installed. uv keeps its interpreter cache under `~/.cache/uv`.

## Claude CoWork

CoWork runs Claude Code on the host with a per-session configuration directory and passes
plugins inline (`--plugin-dir`). It reads none of `~/.claude/settings.json` hooks,
`~/.claude/rules`, `~/.claude/agents` or `~/.claude/skills`, so the script installer has no effect
there. Plugins reach CoWork through the organisation's plugin sync or a marketplace added in
CoWork; plugin hooks, agents and skills load there.

Limits:

- Hooks run on the host, so state and the handoff listing use `~/.context-guard` as in the CLI,
  provided the host process keeps the user's `HOME` (not yet observed directly).
- The model's shell runs in a Linux VM with its own home; `~/.context-guard` is not visible from it.
  The file tools run on the host but need permission outside the folders the user selected. To let the
  model write handoffs without prompts, bake a handoff directory inside a selected folder:
  `--set paths.handoff_dir=/path/to/selected/folder/handoffs`.
- `${CLAUDE_PLUGIN_DATA}` lives under the per-session configuration directory and does not persist
  across CoWork sessions, so it is not used for state.
- Agent names are namespaced (`context-guard:<role>`) in plugin installs; hooks strip the prefix to
  find the role.

## Adding a runtime package

`core/package.py` is runtime-neutral. A runtime gains a package by adding
`adapters/<rt>/plugin.py` with:

- `plugin_spec(config) -> core.package.PluginSpec(manifest_file, manifest, hooks_file, hooks,
root_token, files)`: the native manifest and its path, the hooks file content and its path (both
  None for a plugin that registers no hooks), the token hook commands use for the plugin root, and
  rendered native files (reuse
  `core.render` with the adapter's `mapping.runtime_mapping(config)`). Hook commands should call
  `sh "<root_token>/hooks/context-guard-hook" <script> <args>` so interpreter discovery and fail-open
  behaviour stay shared.
- `marketplace(name, spec) -> (relative path, listing)`: the runtime's marketplace file.

`cli.py package --runtime <rt>` then works without CLI changes; the engine vendors
`adapters/<rt>/` only, and `--runtime all` and the release workflow pick the runtime up. Known targets:

- Cursor: `adapters/cursor/plugin.py`; layout and install in [cursor.md](cursor.md).
- Codex: `adapters/codex/plugin.py`; layout and install in [codex.md](codex.md).
- Genie: `adapters/genie/plugin.py`; layout, install and unsupported wake behavior in
  [genie.md](genie.md).
- Organisation marketplaces that serve Claude-format plugins (`.claude-plugin/plugin.json` +
  `skills/`) to several runtimes can take the Claude package as is.

## Live roster check

`scripts/plugin_live.sh check --run` also runs a roster case per runtime (`ROSTER_TIMEOUT`, default 240 s).
A parent on another model spawns one role without a per-spawn model (`investigator`, as `context-guard:investigator` for Claude; Cursor `scout`; Genie `runner`), and
`scripts/roster_check.py` compares the subagent's observed model with the role's tier model in
`adapters/<runtime>/config.json` (Cursor: the tier's `call` slug). Observed model: Claude, `message.model`
of the spawn's stream-json messages; Cursor, the completed Task call's `args.model` (the rendered role files
are copied to the work dir's `.cursor/agents/`, since `cursor-agent` ignores `~/.cursor/agents`); Codex and
Genie, the subagent rollout's last `turn_context` model (a forked rollout carries the parent's turns first).
Cursor's policy has the parent pass the tier slug on every Task, so a passed slug passes and another
passed model fails. A Genie case whose parent session ran on the expected model fails as inconclusive. Codex and Genie need their role agents installed
(`adapters/<rt>/agents.py install`).
