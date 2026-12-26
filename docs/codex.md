# Codex

Shared behaviour is in [architecture.md](architecture.md). This page lists only what differs.

## Configuration directory

The installer and plugin helpers use `CODEX_HOME`, defaulting to `<home>/.codex` when it is empty
or unset; they reject a relative value, which hooks ignore (failing open to the default). Hooks,
config, agent registrations, skills and the instruction block all target that directory. Use the
same environment for install, status, doctor and uninstall. Each resolved directory is its own
target in `~/.context-guard/installation.json`; setup-offer markers of an alternate directory
append a 32-character hash of its resolved path. `update --apply` reinstalls every recorded
directory. Handoffs, hook state and the kit remain shared under `~/.context-guard`; the kit stays
until the last profile is removed. `--home` does not override `CODEX_HOME`; unset it or point it into the
temporary home for sandbox checks. Transcript reads follow hook payload paths.

| item                 | Codex                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Telemetry            | Tail of the rollout JSONL (`transcript_path`, last `rollout.tail_bytes`, 2 MiB): latest `token_count` `last_token_usage` and `model_context_window`. A compaction record after it invalidates the count. For subagents, the single `rollout-*<agent_id>.jsonl` in the parent rollout's date directory or the day before or after.                                                                                                              |
| Events               | `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`, `SubagentStop` in `~/.codex/hooks.json` (merged; left as is when it already holds exactly these handlers). `SubagentStop` always passes; it only starts the root waker (see [How the orchestrator is woken](#how-the-orchestrator-is-woken)).                                                                                                                                       |
| Subagent detection   | `agent_id` present. Subagent hooks carry the parent's `session_id`, so state is keyed by `agent_id`. `SessionStart` and `Stop` never fire in subagents.                                                                                                                                                                                                                                                                                        |
| Channel              | Handoff list and notices through `SessionStart` `additionalContext`. `PostCompact` cannot carry context, so compaction is handled by `SessionStart` with `source: compact` (re-arms tiers, re-injects). Context is composed within `context_budget` (`session_bytes` for SessionStart and compact, `note_bytes` for prompt and tool notes), below the native check at the defaults (9000 and 2000); `session_bytes` above the session limit (about 24,000 bytes at the shipped 6000) or `note_bytes` above 10,000 is not capped by configuration and spills as described next. Codex checks each handler's context against 2,500 approximate tokens (UTF-8 bytes / 4, rounded up) and spills a larger one to a temporary file, giving the model only a head and tail preview and the path; the SessionStart handler sets `additionalContextLimit` (same unit) from `hook_output.session_context_limit` (6000, about 24,000 bytes; env `CONTEXT_GUARD_HOOK_OUTPUT_SESSION_CONTEXT_LIMIT`, applied at install). Source: `codex-rs/hooks/src/output_spill.rs` at `rust-v0.169.0`; confirmed live on 0.169.0 against a local mock endpoint, where every hook context arrives as its own developer message.                    |
| Notes                | UserPromptSubmit/PostToolUse `additionalContext` in the same hook, logged as `note` and `note_delivered`; block `{"decision":"block","reason","systemMessage"}`; Stop refresh as `decision: block` (continue).                                                                                                                                                                                                                                 |
| Agents               | `~/.codex/agents/<role>.toml`, registered in a kit-owned `[agents.<role>]` section of `config.toml` (parsed with `tomllib`). Codex rewrites `config.toml` itself and inserts new tables (hook trust, projects, tui) before the trailing END marker, so install and uninstall move any table other than the kit's `[agents.<role>]` to just after the section. An edited kit table or an existing agent name outside the section is a conflict. |
| Capability limits    | Role TOML ignores `sandbox_mode`, approval, network and MCP; subagents inherit the parent turn. Only `features.shell_tool = false` is real (set when `shell` is false). `write`, `network`, `mcp`, `git_push` are advisory lines in `developer_instructions` and listed as not enforced in the `delegation` skill's role table.                                                                                                                            |
| Per-spawn override   | `spawn_agent` `model` and `reasoning_effort`; the `delegation` skill asks for `agent_type` and `fork_turns: "none"`. A spawn without `model` runs the role file, which pins the role's default tier, and is logged as `subagent_spawn` with that tier and its `model`/`effort` (a different `reasoning_effort` alone is matched to its tier).                                                                                                             |
| Shell handoff access | Shell tools resolve relative handoff paths against the call's `workdir`, else the payload `cwd`.                                                                                                                                                                                                                                                                                                                                               |
| Transcripts          | `~/.codex/sessions/<yyyy>/<mm>/<dd>/`.                                                                                                                                                                                                                                                                                                                                                                                                         |

## How the orchestrator is woken

Codex starts no root turn when a background subagent's final answer reaches an idle root (the
native `wake_on_agent_messages` feature is still under development and off by default), while
the `delegation` skill tells the orchestrator to end its turn instead of polling. context-guard closes the
gap with the `SubagentStop` hook, which runs in the child and carries the root rollout as
`transcript_path`, the root thread as `session_id` and the child thread as `agent_id`:

1. The hook returns `{}` at once after starting `adapters/codex/waker.py` detached (own
   session, no inherited pipes, output appended to `~/.context-guard/state/codex/waker.log`).
   It starts nothing when the rollout file name does not end in the root's thread id (a nested
   subagent) or the rollout is missing.
2. The waker polls the root rollout every 0.5 s, up to 15 s, for the child's `item_completed`
   `SubAgentActivity` record of kind `completed`; the hook can fire a few milliseconds before
   Codex writes it. Without that record it still proceeds: the hook fired, so the child stopped.
   It does not wait for the child's final answer, which Codex writes only inside the woken turn.
3. It skips when the root is in a turn (the last `task_started` has no later `task_complete`
   or `turn_aborted`): the answer then arrives in that turn. Otherwise it takes a per-root lock
   under `state/codex/wakes/`, waits 1 s so sibling completions share one wake, and skips again
   when the root is now busy, took a turn after the completion, or a wake queued in the last
   60 s has not started its turn yet.
4. It runs `codex queue --thread <root> --message "[context-guard] subagent <agent path or
   id> finished; its result is waiting."` (30 s timeout) with `CODEX_HOME` set to the hook's
   Codex home (`$CODEX_HOME`, else `~/.codex`). Codex appends it to the durable queue that every
   app server on that home shares; the one that has the root loaded starts a turn with it.

Each attempt logs one line and one `subagent_wake` event (`sent`, `skipped` or `failed` with the
reason). A failure, such as `codex` missing from `PATH` or an app server that does not know
`thread/queue/add`, changes nothing else.

- The wake appears in the root's transcript as a user message tagged `[context-guard]`, visible
  to the user and the model.
- Latency: under a second when a socket app server owns the root; 6–9 s with the desktop app,
  whose app server picks up queue changes by polling.
- Every wake costs one root model round. It is skipped when Codex's native wake is enabled in
  `config.toml` (`[features] wake_on_agent_messages = true`) to avoid double turns; enabling it
  only with `--enable` on the command line is not detected.
- A root that no app server has loaded (window closed) keeps the queued message and takes the
  turn when it is next opened.
- `SubagentStop` is a new hook handler: Codex runs it only after it is approved once in `/hooks`.
- Switch: `subagents.wake_parent` (default `true`) in `~/.context-guard/config.json` (top level
  or `runtimes.codex`), or `CONTEXT_GUARD_SUBAGENTS_WAKE_PARENT=0`.
- Live check: `scripts/plugin_live.sh check --run` drives the real Codex home through a
  `codex app-server` it starts on stdio (`codex exec` exits after its turn, so no process would
  keep the root loaded). The root spawns a background subagent that sleeps 20 s and answers a
  token; the case passes when a later root turn quotes it, the root rollout records that turn with
  trigger `queue`, and `waker.log` has a `sent` line for the root. The thread is archived and the
  app server stopped afterwards; a running daemon or desktop app only sees the queued message.

## Handoff write access

Handoffs live in `~/.context-guard/handoffs` (`paths.handoff_dir`), outside the workspace. The
`workspace-write` sandbox writes only the workspace and temporary directories, so every handoff
write escalates, and with `approvals_reviewer = "auto_review"` the reviewer can reject it as an
unrelated write prompted by context-guard instructions. Codex reads extra sandbox roots from
`[sandbox_workspace_write].writable_roots` in `config.toml`, so with `handoff_access.enabled`
(default `true`) the install adds the absolute handoff directory there, and nothing else: not
`~/.context-guard`, which also holds the kit and hook code.

- No `sandbox_workspace_write` table: a marked block (`# BEGIN context-guard handoff access` …
  `# END context-guard handoff access`) creates it with `writable_roots = ["<dir>"]`, placed
  just before the agents section so Codex keeps inserting its own tables into that section,
  whose eviction moves them out. Tables Codex inserts into a block that ends the file are
  moved after it the same way.
- A `[sandbox_workspace_write]` table without `writable_roots`: one owned line after its header,
  `writable_roots = ["<dir>"]  # context-guard handoff access`.
- `writable_roots` already holding the directory: no change.
- Any other shape (a `writable_roots` without the directory, an inline table, dotted keys):
  no change, and install prints `[codex] note: <config.toml>: ...` asking you to add the
  directory yourself. It is not a conflict; the agents still register.

Each edit is checked with `tomllib` to change nothing but that key. Uninstall removes exactly the
block or line; an edited one (for example after changing `paths.handoff_dir`) is kept and
reported as a conflict.

The script install includes the edit in its `config.toml` change. A plugin user runs, once:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/codex/access.py install   # or uninstall
```

`access.py` makes the same edit in `$CODEX_HOME/config.toml` (else `~/.codex/config.toml`) under
its own `codex-handoff-access` helper entry in `~/.context-guard/installation.json`, with
`--dry-run` and `--home` like `agents.py`. The plugin's `SessionStart` offers it once,
ever: only while `handoff_access.enabled` is true, `config.toml` is missing or parses without the
directory (an unreadable or invalid file gets no offer), the installation record is readable and
holds neither a `codex` target with `orchestration` nor a `codex-handoff-access` helper for the
profile, and the marker
`~/.context-guard/state/offers/codex-handoff-access` is missing; the hook creates the marker, and
`access.py install` does too.

To opt out, set `"handoff_access": {"enabled": false}` in `~/.context-guard/config.json`, then run
`access.py uninstall` (plugin) or rerun `cli.py install --runtime codex` (script install), or
delete the owned block or line by hand.

## Persistent guidance

`install` writes the orchestration entry (`content/policy/orchestration.md`) as a second marked block
(`<!-- BEGIN context-guard orchestration ... -->` to `<!-- END context-guard orchestration -->`) in
`~/.codex/AGENTS.md` (`CODEX_HOME`), independent of the engineering block. Hooks inject no static
guidance. Ownership, conflicts, symlinked `AGENTS.md` and upgrades are in
[Persistent guidance](architecture.md#persistent-guidance). `AGENTS.override.md` in the same directory
replaces `AGENTS.md`; install, and `doctor` for a script install, note it for both blocks.

Verified with Codex 0.179.0 for the script install: the primary agent, a default subagent and a `scout`
subagent each load the entry once, beside the engineering block, and the primary agent keeps it after automatic
compaction. Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` appends a marked block (`<!-- BEGIN context-guard engineering ... -->`
to `<!-- END context-guard engineering -->`) to `~/.codex/AGENTS.md` (`CODEX_HOME`), after a blank line;
uninstall removes the block and that blank line, and a file the install created is removed when
empty. The block references the kit's `content/engineering/*.md` by absolute path. Codex loads this
file for the primary session and for every subagent, role-less or custom-role, and it survives
compaction; this was verified natively. A more specific `AGENTS.override.md` in the same directory
replaces `AGENTS.md`, so the block is not loaded then. A symlinked `AGENTS.md` is reported as a
conflict and left alone, unless its target already holds the current block: install then leaves the block
unclaimed and uninstall does not remove it ([why](architecture.md#persistent-guidance)). Install and update
bring an unedited block to its current rendering; a block you edited is kept and reported. So is a block
from before 0.5.0 whose text differs from the current one: remove it by hand and rerun `install`.

The component also installs the `investigation`, `design`, `verification` and `review` skills as
owned files in `~/.codex/skills/<name>/SKILL.md` (`CODEX_HOME`), the native user skills directory. A skill of your own with
one of these names is never overwritten
([conflicts and recovery](architecture.md#owned-files-conflicts-and-recovery)).

A session lists the four skills by name and path without their descriptions, so the activation section of the
block is what tells the model when they help. Invoke a skill as `$review`; `/review` is Codex's own review
command, not this skill.
[Invocation on every runtime and what was verified](feature-registry.md#engineering-skill-discovery-and-invocation).

## Tiers

<!-- BEGIN generated: tiers -->
| tier | model | effort |
| --- | --- | --- |
| cheap | `gpt-6-luna` | `low` |
| standard | `gpt-6.1-sol` | `medium` |
| deep | `gpt-6.1-sol` | `high` |
<!-- END generated: tiers -->

## Plugin

`cli.py package --runtime codex --out DIR [--marketplace NAME]` renders a Codex plugin (shared
packaging rules in [distribution.md](distribution.md)). Use one path per runtime: with both the
installed kit and the plugin, both sets of hooks fire.

| file                                   | role                                                                                                                                                                                                                                                                                                     |
| -------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `.codex-plugin/plugin.json`            | `name`, `version`, `description`, `skills: "./skills/"`, `hooks: "./hooks/hooks.json"`, `interface` (`displayName`, `shortDescription`, `developerName`, `category`). No `.claude-plugin/` or root `plugin.json`: Codex reads those too and would mix formats.                                           |
| `hooks/hooks.json`                     | The installer's handler groups (same events, timeout and `additionalContextLimit`), each `sh "${PLUGIN_ROOT}/hooks/context-guard-hook" adapters/codex/hooks.py <event>`. Codex sets `PLUGIN_ROOT` in the hook environment.                                                                               |
| `skills/<name>/SKILL.md`               | Rendered like the installer's; Codex names them `context-guard:<skill>`. `install-context-guard` is not shipped.                                                                                                                                                                                         |
| `skills/delegation/roles/<role>.md`    | Role brief for a home without the named role agents: the role body plus an advisory line for every denied capability, shell included. The `delegation` skill spawns Codex's default agent with the role's tier `model` and `reasoning_effort` and starts the message with the brief. |
| `core/`, `content/`, `adapters/codex/` | Vendored code.                                                                                                                                                                                                                                                                                           |

`.agents/plugins/marketplace.json` (with `--marketplace`) lists the plugin as
`{"source": "local", "path": "./plugins/context-guard"}` with the manifest `version`,
`installation: AVAILABLE` and `authentication: ON_INSTALL`.

### Installing the plugin

1. Add the marketplace and the plugin: `codex plugin marketplace add <owner/repo|path>` (for a
   release, the unzipped `context-guard-marketplace-<version>.zip` directory), then
   `codex plugin add context-guard@<marketplace>` (`context-guard@context-guard` for a release).
   Codex copies it to `~/.codex/plugins/cache/<marketplace>/context-guard/<version>/`, the
   `<plugin root>` below.
2. Start Codex and trust the hooks in `/hooks`. Plugin hooks run only after this review, and a
   plugin update that changes the hooks needs a new one. context-guard never writes hook trust.
3. Optional, for the named subagents: run the agents command below, then start a new session.
   Without them the `delegation` skill spawns Codex's default agent per role, and the first
   session offers this command once.
4. Persistent guidance: a main session offers
   `sh "<plugin root>/hooks/context-guard-hook" adapters/codex/instructions.py install` once, with
   your consent; accept it, or run it yourself, to load the entry
   ([Persistent guidance](architecture.md#persistent-guidance)). Without it there is no
   persistent guidance. Run it with `uninstall` before removing the plugin.
5. Optional, so handoff writes skip sandbox approval: run the `access.py` command from
   [Handoff write access](#handoff-write-access) (the first session offers it once).
6. Verify: `/hooks` lists the five context-guard handlers as trusted, and after a prompt
   `~/.context-guard/state/codex/events.jsonl` ends with a `prompt` record; with the agents,
   `~/.codex/agents/` holds one `<role>.toml` per role.

Updating: replace the marketplace directory with the new release (or `codex plugin marketplace
upgrade` for a Git marketplace), reinstall with `codex plugin remove` and `codex plugin add
context-guard@<marketplace>`, review `/hooks` if asked, and rerun the agents command from the new plugin root so the role files match.
From the `marketplace` branch ([distribution.md](distribution.md#marketplace-branch)):
`codex plugin marketplace add <git-url> --ref marketplace` (or `owner/repo@marketplace`),
then `codex plugin add context-guard@context-guard`. Update with `codex plugin marketplace upgrade`
alone: it refreshes the marketplace and the installed plugin from the git revision, including
same-version changes, and needs no remove and add. Codex reports the plugin's hooks `modified`
after any content change, so review `/hooks` again after every update. Adding from another ref is
refused until `codex plugin marketplace remove context-guard`; to roll back, remove, add with
`--ref marketplace/v<old>` (or a commit SHA) and `codex plugin add`. Before rolling back to 0.5.0 or earlier,
[remove the persistent guidance](architecture.md#persistent-guidance). An update or rollback leaves installed role agents unchanged: rerun
`adapters/codex/agents.py install` through the updated plugin's launcher, then start a new session.

The combined marketplace also lists `context-guard-genie`, the Genie package. Codex installs it
without a warning and lists its skills as `context-guard-genie:<skill>`, with hooks that run
`adapters/genie/hooks.py`; use only `context-guard@context-guard` in Codex.

Removing: run the agents, instructions and access commands with `uninstall` first (they live in the plugin), then
`codex plugin remove context-guard@<marketplace>`.

Plugins cannot ship agents (Codex loads them only from `~/.codex/agents/*.toml` or
`.codex/agents/`) or always-on instructions. To get the named agents, the user runs:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/codex/agents.py install   # or uninstall
```

`agents.py` writes only the role agent TOMLs, rendered exactly as the installer renders them, and
records them in its own `codex-agents` helper entry in `~/.context-guard/installation.json`, so
`uninstall` removes only what it wrote. Edited or foreign files are conflicts and are kept;
`--dry-run` writes nothing; `--home` acts on another home. It does
not touch `config.toml`.

The step is offered once, ever. When `SessionStart` of a main session finds a role's agent missing,
the installation record is readable and holds neither a `codex-agents` helper nor a `codex` script
target with `orchestration` for the profile (the script install renders the agents itself), and the
marker file `~/.context-guard/state/offers/codex-agents` (under
`CONTEXT_GUARD_HOME` when set) is missing, the hook contributes a low-priority note (after the handoff list) that carries the agents command
with the plugin root filled in and asks the model to offer it once, and creates the marker only once that note was
delivered; an omitted note stays eligible for a later session. Later sessions, subagents, and a marker that cannot be
written get no note. `agents.py install` also creates the marker, and `uninstall` keeps it. Delete
the marker to be offered the step again.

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

- Codex loading an entry that the plugin helper installed; the helper writes the same block to the same file.
- Hook output beside the native entry in a live session; tests cover it.
- A role file `model` is documented to win over an explicit spawn `model`; observed calls do not separate the two, so per-spawn override is unproven when the role file also sets a model.
- Injection of `SessionStart` context at compaction time is not distinguishable in rollouts.
- The exact `tool_name` of `spawn_agent` in a real `PostToolUse` payload was not observed (documented alias `Agent`).
- `agent_id` on `UserPromptSubmit`/`PostToolUse` comes from the schema and docs.
- The root wake was verified with codex-cli 0.162.1 and the desktop app's 0.163.0 alpha; a root in Plan mode or after an interrupt, and the `SubagentStop` fields of a nested subagent, were not observed.
