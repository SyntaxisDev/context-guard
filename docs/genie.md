# Genie

Shared behaviour is in [architecture.md](architecture.md). This page lists only what differs.

## Configuration directory

The installer and plugin helpers use `GENIE_HOME`, defaulting to `<home>/.genie` when it is empty
or unset; they reject a relative value, which hooks ignore (failing open to the default). Hooks,
config, skills and the instruction block all target that directory. Use the
same environment for install, status, doctor and uninstall. Each resolved directory is its own
target in `~/.context-guard/installation.json`; setup-offer markers of an alternate directory
append a 32-character hash of its resolved path. `update --apply` reinstalls every recorded
directory. BRIEFs, hook state and the kit remain shared under `~/.context-guard`; the kit stays
until the last profile is removed. `--home` does not override `GENIE_HOME`; unset it or point it into the
temporary home for sandbox checks. Transcript reads follow hook payload paths.

| item | Genie |
| --- | --- |
| Telemetry | Tail of the rollout JSONL from `transcript_path` (last `rollout.tail_bytes`, 2 MiB): latest `token_count.last_token_usage` and `model_context_window`. A later compaction record invalidates the count. Subagent observations report no token usage or context window. Missing or changed telemetry fails open. |
| Events | `SessionStart`, `UserPromptSubmit`, `PostToolUse` in `$GENIE_HOME/hooks.json` (else `~/.genie/hooks.json`). The installer merges only context-guard handlers. |
| Channel | BRIEF list and notices through `SessionStart` `additionalContext`; prompt and tool notes through same-hook `additionalContext`. A compacted session is `SessionStart` with `source: compact`, which points at the BRIEFs the session was using. Context is composed within `context_budget` (`session_bytes` for SessionStart and compact, `note_bytes` for prompt and tool notes), below the native check at the defaults (9000 and 2000); `session_bytes` above 24,000 bytes or `note_bytes` above 10,000 is not capped by configuration and spills as described next. Setup offers come after the BRIEF list and are recorded only when delivered. Genie checks each handler's context against 2,500 approximate tokens (UTF-8 bytes / 4, rounded up) and spills a larger one to a temporary file, giving the model only a head and tail preview and the path; the SessionStart handler sets `additionalContextLimit` (same unit) from `hook_output.session_context_limit` (6000, about 24,000 bytes). Measured on 0.3.0 against a local mock endpoint; the behaviour matches Codex. |
| Delegation | `spawn_agent` takes `agent_type`, `model`, `reasoning_effort` and `fork_turns`; the `delegation` skill asks for `fork_turns: "none"`, because the default copies the full chat. With Genie 0.6.0, both settings were applied, an omitted effort became the named model's default rather than the parent's, and only Genie's own model names were accepted. `genie exec` stops unfinished agents when the parent's turn ends. |
| Tools | Direct `apply_patch`, shell tools, and Genie's namespaced `functions.exec` code mode are searched for [BRIEF names](architecture.md#brief-use). Namespaced `spawn_agent` calls are logged as `subagent_spawn` with the agent type, model and effort the call states. |
| Transcripts | `$GENIE_HOME/sessions/<yyyy>/<mm>/<dd>/` (else `~/.genie/sessions/...`). |

The recorded Genie 0.2.1 hook schemas match the Codex-compatible response contract used by the
adapter. The only observed SessionStart input difference is that Genie's `source` enum has no
`fork` value. Fixtures in `tests/fixtures/genie/` come from `scripts/record_payloads.py` and the
installed Genie binary.

## BRIEF access

BRIEFs live outside the workspace, so the `workspace-write` sandbox does not let a patch or the `brief` command save one.
With `brief_access.enabled` (default `true`), the script installer adds only the resolved store to
`[sandbox_workspace_write].writable_roots` in `$GENIE_HOME/config.toml` or
`~/.genie/config.toml`. Existing settings and foreign shapes are preserved; unsafe shapes produce
an install note instead of a conflict. Uninstall removes only an unedited owned block or line, and either command does the same
to the one an earlier version added for its default handoff directory. A change of `paths.brief_dir` is handled as in
[Codex](codex.md#brief-access).

A plugin user runs this once, then starts a new session:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/genie/access.py install   # or uninstall
```

The helper records its own `genie-brief-access` helper entry in the installation record, creates the store, supports
`--dry-run` and `--home`, and is offered once by `SessionStart` when access is missing. With `brief_access.enabled` false
nothing is added or offered, and rerunning the install removes the access unless you edited it. Edited access stays;
the install reports it, and you remove it yourself.

## Persistent guidance

`install` writes the orchestration entry (`content/policy/orchestration.md`) as a second marked block
(`<!-- BEGIN context-guard orchestration ... -->` to `<!-- END context-guard orchestration -->`) in
`~/.genie/AGENTS.md` (`GENIE_HOME`), independent of the engineering block. Hooks inject no static
guidance. Ownership, conflicts, symlinked `AGENTS.md` and upgrades are in
[Persistent guidance](architecture.md#persistent-guidance). `AGENTS.override.md` in the same directory
replaces `AGENTS.md`; install, and `doctor` for a script install, note it for both blocks.

Verified with Genie 0.6.0 for the script install: the primary agent, a default subagent and a custom-agent subagent
each load the entry once, beside the engineering block, and the primary agent keeps it after automatic compaction.
Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` appends a marked block (`<!-- BEGIN context-guard engineering ... -->`
to `<!-- END context-guard engineering -->`) to `~/.genie/AGENTS.md` (`GENIE_HOME`), after a blank line;
uninstall removes the block and that blank line, and a file the install created is removed when
empty. The block references the kit's `content/engineering/*.md` by absolute path. Genie loads this
file for the primary session and for every subagent, default or custom, and it survives
compaction; this was verified natively. A more specific `AGENTS.override.md` in the same directory
replaces `AGENTS.md`, so the block is not loaded then. A symlinked `AGENTS.md` is reported as a
conflict and left alone, unless its target already holds the current block: install then leaves the block
unclaimed and uninstall does not remove it ([why](architecture.md#persistent-guidance)). Install and update
bring an unedited block to its current rendering; a block you edited is kept and reported. So is a block
from before 0.5.0 whose text differs from the current one: remove it by hand and rerun `install`.

The component also installs the `investigation`, `design`, `verification` and `review` skills as
owned files in `~/.genie/skills/<name>/SKILL.md` (`GENIE_HOME`), the native user skills directory. A skill of your own with
one of these names is never overwritten
([conflicts and recovery](architecture.md#owned-files-conflicts-and-recovery)).

A session lists the four skills with their descriptions. Invoke a skill as `$review`; `/review` is Genie's own
review command, not this skill.
[Invocation on every runtime and what was verified](feature-registry.md#engineering-skill-discovery-and-invocation).

## Plugin

`cli.py package --runtime genie --out DIR [--marketplace NAME]` renders a Genie plugin. Use either
the script install or plugin install, never both, because both register the same hooks.

From a checkout, the repository installer packages and installs the Genie plugin and its persistent
guidance in one command:

```sh
scripts/plugin_live.sh install --only genie
```

This changes the real Genie home, removes an existing Genie script install, and uses
`~/.context-guard/plugins` as the local marketplace. Preview it first with `--dry-run`; reverse it
with `scripts/plugin_live.sh uninstall --only genie`.

| file | role |
| --- | --- |
| `.codex-plugin/plugin.json` | Genie plugin metadata, skills path, author and interface fields. Hooks are discovered from root `hooks.json`; the current Genie validator rejects a top-level `hooks` field. |
| `hooks.json` | The three handler groups, each running `adapters/genie/hooks.py` through the packaged launcher. |
| `skills/<name>/SKILL.md` | Rendered `delegation` and `brief` skills; `install-context-guard` is omitted. |
| `skills/brief/brief` | The `brief` command's launcher, run with `sh`. |
| `core/`, `content/`, `adapters/genie/` | Vendored implementation; tests and caches are excluded. |

The plugin id is `context-guard-genie`, not `context-guard`: Genie shares Codex's listing path
(`.agents/plugins/marketplace.json`) and manifest path, and the two plugins must have different
names. The marketplace is still named `context-guard`, so the id is `context-guard-genie@context-guard`.
In the combined marketplace Codex's entry is first and Genie's is selected by this explicit id.

Install a packaged marketplace and plugin with:

```sh
genie plugin marketplace add <marketplace directory>
genie plugin add context-guard-genie@<marketplace>
```

From the `marketplace` branch ([distribution.md](distribution.md#marketplace-branch)), use the same
commands as Codex with `genie`: `genie plugin marketplace add <git-url> --ref marketplace`
(or `owner/repo@marketplace`), `genie plugin add context-guard-genie@context-guard`, and
`genie plugin marketplace upgrade` alone to update. Rollback is `marketplace remove`, then add with
`--ref marketplace/v<old>` or a commit SHA, then `plugin add`. Before rolling back to 0.5.0 or earlier,
[remove the persistent guidance](architecture.md#persistent-guidance). Genie requires hook trust;
whether a content change asks for it again is unverified, so check after every update.

Role agents that 0.6.0 or earlier set up through its agents command stay after the plugin updates. Run the
persistent-guidance command below, with `install` or `uninstall`, to remove them; a main session offers it once.
It keeps and reports an agent file you edited or `config.toml` still names
([what is removed and kept](architecture.md#persistent-guidance)).

Genie lists the skills as `context-guard-genie:delegation` and `context-guard-genie:brief`; the
packaged skills refer to each other by plain name. BRIEF access and state are keyed by runtime, not plugin id. The plugin cache path is
`plugins/cache/<marketplace>/context-guard-genie/<version>`.

Both listing entries are visible to Genie. `context-guard@context-guard` installs the Codex package
there, so installing both ids registers both sets of hooks (7 handlers) and two skill sets; install only
`context-guard-genie`. Codex installs the Genie entry without a warning, which is why the entry is
selected only by its explicit id.

Start Genie, review and trust the hooks, and start a new thread. A main session offers, once and
with your consent, `sh "<plugin root>/hooks/context-guard-hook" adapters/genie/instructions.py install`, which writes the
orchestration entry; without it there is no persistent guidance
([Persistent guidance](architecture.md#persistent-guidance)). Run it with `uninstall` before removing the plugin.
Verify that a prompt creates `~/.context-guard/state/genie/events.jsonl` and `/hooks` shows the
three trusted handlers.

## Unsupported

- **Idle-parent wake:** Genie 0.2.1 has no public equivalent of `codex queue --thread ...`, so
  there is no waker to start. Genie still delivers
  subagent results through its native collaboration channel while the parent is running, but
  context-guard cannot start a new parent turn after the parent becomes idle. Observed once, with Genie
  0.6.0 in an open session: an agent still running when the parent's turn ended continued, no parent turn
  followed on its own, and the result entered the next user turn, after the parent's first response and
  tool call in it.

## Unverified

- Add, update, rollback and skill discovery are verified with Genie 0.3.0. The repository smoke script does not exercise a live plugin install, and the hook trusted-to-`modified` transition and BRIEF saves in a live session are unverified.
- The exact `tool_name` of a real `spawn_agent` PostToolUse payload was not present in the recorded
  local rollouts; namespaced and bare forms are accepted and unit-tested.

The [current Genie CLI limitations](https://docs.databricks.com/aws/en/genie-code/genie-code-cli#limitations)
state that model selection is managed by Databricks, so accepting a model-shaped profile field
does not establish a model-pinned invocation. Local Genie 0.3.0 help exposes no demonstrated
idle-parent queue.
