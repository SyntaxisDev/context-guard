# Genie

Shared behaviour is in [architecture.md](architecture.md). This page lists only what differs.

## Configuration directory

The installer and plugin helpers use `GENIE_HOME`, defaulting to `<home>/.genie` when it is empty
or unset; they reject a relative value, which hooks ignore (failing open to the default). Hooks,
config, agent registrations, skills and the instruction block all target that directory. Use the
same environment for install, status, doctor and uninstall. Each resolved directory is its own
target in `~/.context-guard/installation.json`; setup-offer markers of an alternate directory
append a 32-character hash of its resolved path. `update --apply` reinstalls every recorded
directory. Handoffs, hook state and the kit remain shared under `~/.context-guard`; the kit stays
until the last profile is removed. `--home` does not override `GENIE_HOME`; unset it or point it into the
temporary home for sandbox checks. Transcript reads follow hook payload paths.

| item | Genie |
| --- | --- |
| Telemetry | Tail of the rollout JSONL from `transcript_path` (last `rollout.tail_bytes`, 2 MiB): latest `token_count.last_token_usage` and `model_context_window`. A later compaction record invalidates the count. Subagent rollouts are found by `agent_id` beside the parent date directory, including the adjacent days. Missing or changed telemetry fails open. |
| Events | `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`, `SubagentStop` in `$GENIE_HOME/hooks.json` (else `~/.genie/hooks.json`). The installer merges only context-guard handlers. `SubagentStop` validates and passes; see [Unsupported](#unsupported). |
| Channel | Handoff list and notices through `SessionStart` `additionalContext`; prompt and tool notes through same-hook `additionalContext`; prompt blocks include `reason` and `systemMessage`; Stop refresh uses `decision: block` to continue. A compacted session is `SessionStart` with `source: compact`. Context is composed within `context_budget` (`session_bytes` for SessionStart and compact, `note_bytes` for prompt and tool notes), below the native check at the defaults (9000 and 2000); `session_bytes` above 24,000 bytes or `note_bytes` above 10,000 is not capped by configuration and spills as described next. Setup offers come after the handoff list and are recorded only when delivered. Genie checks each handler's context against 2,500 approximate tokens (UTF-8 bytes / 4, rounded up) and spills a larger one to a temporary file, giving the model only a head and tail preview and the path; the SessionStart handler sets `additionalContextLimit` (same unit) from `hook_output.session_context_limit` (6000, about 24,000 bytes). Measured on 0.3.0 against a local mock endpoint; the behaviour matches Codex. |
| Agents | `$GENIE_HOME/agents/<role>.toml` (else `~/.genie/agents`), registered in a kit-owned `[agents.<role>]` section of `config.toml`. User tables and settings are preserved and uninstall reverses only the owned section. |
| Capabilities | `features.shell_tool = false` is enforced for a role without shell. Write, network, MCP and git-push restrictions are advisory because subagents inherit the parent turn's sandbox and approvals. |
| Per-spawn override | `spawn_agent` `model` and `reasoning_effort`; named roles use `agent_type` and `fork_turns: "none"`. Plugin users without installed role agents spawn the default agent with the packaged role brief. |
| Tools | Direct `apply_patch`, shell tools, and Genie's namespaced `functions.exec` code mode are classified for handoff reads/writes. Namespaced `spawn_agent` calls are logged as delegation events. |
| Transcripts | `$GENIE_HOME/sessions/<yyyy>/<mm>/<dd>/` (else `~/.genie/sessions/...`). |

The recorded Genie 0.2.1 hook schemas match the Codex-compatible response contract used by the
adapter. The only observed SessionStart input difference is that Genie's `source` enum has no
`fork` value. Fixtures in `tests/fixtures/genie/` come from `scripts/record_payloads.py` and the
installed Genie binary.

## Handoff Write Access

Handoffs live outside the workspace by default. With `handoff_access.enabled` (default `true`),
the script installer adds only the resolved handoff directory to
`[sandbox_workspace_write].writable_roots` in `$GENIE_HOME/config.toml` or
`~/.genie/config.toml`. Existing settings and foreign shapes are preserved; unsafe shapes produce
an install note instead of a conflict. Uninstall removes only an unedited owned block or line.

A plugin user runs this once, then starts a new session:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/genie/access.py install   # or uninstall
```

The helper records its own `genie-handoff-access` helper entry in the installation record, supports `--dry-run` and
`--home`, and is offered once by SessionStart when access is missing.

## Persistent guidance

`install` writes the orchestration entry (`content/policy/orchestration.md`) as a second marked block
(`<!-- BEGIN context-guard orchestration ... -->` to `<!-- END context-guard orchestration -->`) in
`~/.genie/AGENTS.md` (`GENIE_HOME`), independent of the engineering block. Hooks inject no static
guidance. Ownership, conflicts, symlinked `AGENTS.md` and upgrades are in
[Persistent guidance](architecture.md#persistent-guidance). `AGENTS.override.md` in the same directory
replaces `AGENTS.md`; install, and `doctor` for a script install, note it for both blocks.

Verified with Genie 0.6.0 for the script install: the primary agent, a default subagent and a `scout` subagent
each load the entry once, beside the engineering block, and the primary agent keeps it after automatic compaction.
Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` appends a marked block (`<!-- BEGIN context-guard engineering ... -->`
to `<!-- END context-guard engineering -->`) to `~/.genie/AGENTS.md` (`GENIE_HOME`), after a blank line;
uninstall removes the block and that blank line, and a file the install created is removed when
empty. The block references the kit's `content/engineering/*.md` by absolute path. Genie loads this
file for the primary session and for every subagent, role-less or custom-role, and it survives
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

## Tiers

<!-- BEGIN generated: tiers -->
| tier | model | effort |
| --- | --- | --- |
| cheap | `gpt-5.6-luna` | `low` |
| standard | `gpt-5.6-sol` | `medium` |
| deep | `gpt-5.6-sol` | `high` |
<!-- END generated: tiers -->

## Plugin

`cli.py package --runtime genie --out DIR [--marketplace NAME]` renders a Genie plugin. Use either
the script install or plugin install, never both, because both register the same hooks.

From a checkout, the repository installer packages and installs the Genie plugin plus named role
agents in one command:

```sh
scripts/plugin_live.sh install --only genie
```

This changes the real Genie home, removes an existing Genie script install, and uses
`~/.context-guard/plugins` as the local marketplace. Preview it first with `--dry-run`; reverse it
with `scripts/plugin_live.sh uninstall --only genie`.

| file | role |
| --- | --- |
| `.codex-plugin/plugin.json` | Genie plugin metadata, skills path, author and interface fields. Hooks are discovered from root `hooks.json`; the current Genie validator rejects a top-level `hooks` field. |
| `hooks.json` | The five handler groups, each running `adapters/genie/hooks.py` through the packaged launcher. |
| `skills/<name>/SKILL.md` | Rendered `delegation` and `handoff` skills; `install-context-guard` is omitted. |
| `skills/delegation/roles/<role>.md` | Runtime-neutral role body plus advisory capability limits, for a home without the named role agents: the `delegation` skill spawns Genie's default agent with the brief. |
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
whether a content change asks for it again is unverified, so check after every update. The named
agents and handoff access commands stay as below. An update or rollback leaves installed role agents unchanged: rerun
`adapters/genie/agents.py install` through the updated plugin's launcher, then start a new session.

Genie lists the skills as `context-guard-genie:delegation` and `context-guard-genie:handoff`; the
packaged skills refer to each other by plain name. Role agents (`$GENIE_HOME/agents`), handoff access and
state are keyed by runtime, not plugin id. The plugin cache path is
`plugins/cache/<marketplace>/context-guard-genie/<version>`.

Both listing entries are visible to Genie. `context-guard@context-guard` installs the Codex package
there, so installing both ids doubles the hooks (10 handlers, two skill sets); install only
`context-guard-genie`. Codex installs the Genie entry without a warning, which is why the entry is
selected only by its explicit id.

Start Genie, review and trust the hooks, and start a new thread. A main session offers, once and
with your consent, `sh "<plugin root>/hooks/context-guard-hook" adapters/genie/instructions.py install`, which writes the
orchestration entry; without it there is no persistent guidance
([Persistent guidance](architecture.md#persistent-guidance)). Run it with `uninstall` before removing the plugin.
The plugin cannot install named agents itself, so run this once if desired:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/genie/agents.py install   # or uninstall
```

The command writes only role TOMLs under `$GENIE_HOME/agents`, records a `genie-agents` helper entry,
preserves edited or foreign files, and supports `--dry-run` and `--home`. Without it,
the `delegation` skill provides the same responsibilities and tiers through the default
agent; the first main session offers the command once, as in Codex. Verify a prompt creates `~/.context-guard/state/genie/events.jsonl` and `/hooks` shows the
five trusted handlers.

## Unsupported

- **Idle-parent wake:** Genie 0.2.1 has no public equivalent of `codex queue --thread ...`. The
  `SubagentStop` hook therefore passes without starting a detached waker. Genie still delivers
  subagent results through its native collaboration channel while the parent is running, but
  context-guard cannot start a new parent turn after the parent becomes idle. The `delegation` skill
  therefore keeps the parent turn active with one long event wait while required results are
  outstanding. Fire-and-forget work may outlive the turn only with explicit notice that delivery
  waits for the user's next turn.
- **Optional model runner:** `genie exec` exposes neither Codex's `-c` configuration overrides nor
  a `--model` flag. context-guard therefore cannot make an isolated, model-pinned classifier,
  planner or calibration call without mutating the user's Genie profile, and the Genie adapter
  makes no model call at all: every classifier, planner and calibration request returns no answer.
  With `runner.enabled` or `classifier.enabled` set, Genie does nothing for them: no prompt is
  labelled, blocked, annotated or handed to the mechanical runner. With `calibration.enabled`, a
  detached calibration worker may still start once enough decisions are logged, but it can only end
  in "not enough data", so calibration never proposes or applies a change. The core warning,
  handoff and delegation policies do not depend on this optional subsystem.

Host report prompts beginning with `[Subagent hand-back]`, `<task-notification>`, or
`<agent-message from="…">` immediately followed by `[Subagent hand-back]` receive at
most a firm warning above the context block tier. Quoted or embedded markers and
markerless `agent-message` wrappers retain ordinary prompt classification. This is
transport framing recognition; the hook payload supplies no authenticated sender field.

## Subagent silence notes

Child hooks carrying `agent_id` and the parent's `session_id` start or refresh silence
tracking, retaining the child role and its own rollout path. The adapter also observes child
rollout modification times, so text generation can rearm activity without a tool call.
`SubagentStop` retires tracking. The next root `SessionStart`, prompt or tool response adds
one model-facing note and `subagent_silent` event per inactive period after
`subagents.silence_minutes` (default 10). Refused prompts retain pending notes; child hooks
keep their leaf budgets and never receive silence notes. No role or ancestry
is inferred from a T3 transport envelope.

Tracking begins at the first observed child hook, rather than guessing an identity from a
scrubbed spawn result. A child that never emits a hook is not tracked. Idle roots receive
silence notes only at their next hook opportunity; Genie starts no idle waker. These
contracts are covered offline with temporary homes; fresh native delivery has not been
measured.

## Unverified

- The orchestration entry reaching a model, its delivery to subagents and its presence after compaction.
- Add, update, rollback and skill discovery are verified with Genie 0.3.0. The repository smoke script does not exercise a live plugin install, and the hook trusted-to-`modified` transition and handoff writes in a live session are unverified.
- The exact `tool_name` of a real `spawn_agent` PostToolUse payload was not present in the recorded
  local rollouts; namespaced and bare forms are accepted and unit-tested.
- Per-spawn model override precedence when a named role file also pins a model is not observed.

The [current Genie CLI limitations](https://docs.databricks.com/aws/en/genie-code/genie-code-cli#limitations)
state that model selection is managed by Databricks. Accepting a model-shaped profile field
does not establish a model-pinned invocation; the runner gap remains until native behavior
supports that contract. Local Genie 0.3.0 help exposes no demonstrated idle-parent queue.
