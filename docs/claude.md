# Claude Code

Shared behaviour is in [architecture.md](architecture.md). This page lists only what differs.

## Configuration directory

Every `~/.claude` path below uses `CLAUDE_CONFIG_DIR` when set. The adapter accepts an
absolute path or expands a leading `~/` against the selected user home; an empty value
uses `<home>/.claude`. Other relative paths are rejected by installation commands, and
hooks fail open. The script installer, plugin handoff permission helper and permission
checks all use this directory. Transcript reads use the paths supplied in hook payloads.

Use the same environment when installing, checking or uninstalling each profile. Each resolved
config directory is its own target in `~/.context-guard/installation.json`, with its own
ownership; setup-offer markers of an alternate directory append a stable 32-character hash of its
resolved path. Handoffs, hook state and the kit remain shared under `~/.context-guard`; removing
one profile keeps the kit while another profile is installed, and `update --apply` reinstalls
every recorded profile. `--home` selects the user home, not the Claude configuration directory.
For isolated checks, unset `CLAUDE_CONFIG_DIR` or set it to a temporary directory.

| item | Claude Code |
| --- | --- |
| Telemetry | Tail of the session transcript JSONL: latest main-context assistant input usage (cache tokens included, output excluded). The window comes from `context_windows` patterns (model id to window), replaced by the learned compaction point (tokens before an auto compaction, recorded via `PreCompact`/`PostCompact`) once known. |
| Events | `SessionStart`, `UserPromptSubmit`, `PostToolUse` (matcher `*`), `Stop`, `PreCompact`, `PostCompact`, `SubagentStop` in `~/.claude/settings.json` (merged; left as is when it already holds exactly these groups). The compact events only maintain the learned window; `SubagentStop` only ends background subagent tracking. |
| Subagent detection | `agent_id` on `UserPromptSubmit`/`PostToolUse`. `agent_type` alone is not enough (also set for `--agent` sessions). `Stop` fires only for the main agent. |
| Channel | Persistent guidance in the owned file `~/.claude/rules/context-guard.md` ([Persistent guidance](architecture.md#persistent-guidance)); handoff list through `SessionStart` `additionalContext`, which Claude Code sends again after compaction (`source: compact`), so the list is redelivered there. Context is composed whole within `context_budget` (`session_bytes` for session context, `note_bytes` for prompt and tool notes) and never clipped. Claude Code 2.1.311 caps each hook output string at 10,000 UTF-16 code units, not configurable; a longer one is saved to a file and the model gets only the path and a 2,000-unit preview (measured against a local mock endpoint). The budgets are context-guard limits; the shipped defaults (9000 and 2000) stay below that native cap, and a configured budget above 10,000 bytes is not capped by configuration, so context larger than 10,000 units reaches the model only as that path and preview. |
| Notes | `hookSpecificOutput.additionalContext` in the same hook, logged as `note` and `note_delivered`; block and stop refresh as `{"decision":"block","reason"}`. |
| Agents | `~/.claude/agents/<role>.md`, frontmatter `name, description, model, effort`, plus tool restrictions. |
| Capability mapping | `shell: false` gives `tools: Read, Glob, Grep`, which enforces every limit. Otherwise `disallowedTools` lists `Edit, Write, NotebookEdit` when `write` is false and `WebFetch, WebSearch` when `network` is false, but Bash can still do both, and no documented agent setting removes MCP tools, so a shell role's limits are advisory and the role table in the `delegation` skill lists them as not enforced. |
| Per-spawn override | Agent tool `model` alias. No per-call effort: effort is fixed in the agent definition. The tool description discourages setting `model`, so the rendered `delegation` skill explicitly authorises it per tier. Without `model`, `subagent_spawn` logs the role's default tier and that tier's `model`; the logged effort is always the default tier's. |
| Transcripts | `~/.claude/projects/<project-slug>/<session-id>.jsonl`. |
| Silent subagents | `adapters/claude/subagents.py`. An `Agent` `PostToolUse` whose `tool_response.status` is `async_launched` (it also names `agentId`) records a background spawn in the parent's session state: role, spawn time and transcript `<session transcript without .jsonl>/subagents/agent-<id>.jsonl`. The subagent's own `PostToolUse` (parent `session_id` plus `agent_id`) refreshes its last activity, kept to the minute; its `SubagentStop` ends tracking. On each parent `PostToolUse`, `UserPromptSubmit` (unless blocked) and `SessionStart`, a spawn whose last activity (else its spawn time) is older than `subagents.silence_minutes` (10) gets one note per silence period in that same response (role, agent id, minutes, transcript, what to check) and a `subagent_silent` event (role, agent, minutes). |

## How the orchestrator is woken

Claude Code wakes the parent natively. When a background subagent stops, it queues a `<task-notification>` (status, summary, result) and a subagent hand-back message; if the parent's turn has ended, Claude Code starts a new parent turn with them, without a user message, and mid-turn it delivers them at the next tool result. In recorded transcripts a parent turn ended (`stop_hook_summary`), a hand-back or `<task-notification>` arrived seconds to minutes later, and the next record was the parent's own reply. So the `delegation` skill's delivery guidance holds as written: spawn in the background, end the turn, pick up each result as a new turn.

The native wake fixture requires a background `task_started` before the first root `result`;
actual child assistant output
then precedes a matching completed `task_notification`, a new root assistant reply and a
second root `result` in the same session, without an intervening human submission. The first
root reply may mention the known experiment token. Token presence alone therefore cannot
establish either waiting or delivery; ordering against actual child output is required.

Offline conformance replays `tests/fixtures/claude/lifecycle/idle-parent-wake.json` through
an independent validator in `adapters/claude/tests/native_lifecycle.py`. It checks native
session, task, agent, tool and run identities and actual child/notification/root token text.
Negative controls remove each boundary or output, move child output before idle, insert
human submissions and corrupt identities. This proves the captured lifecycle contract;
it does not execute a fresh host or prove interactive-terminal behavior.

Record only an explicit sandbox capture, without reading default runtime homes:

```sh
uv run --python 3.14 python scripts/record_payloads.py --runtime claude \
  --claude-lifecycle-root <capture-directory> [--out <fixture-root>] [--dry-run]
```

This route writes only the lifecycle fixture. The directory contains `wire.jsonl`,
`request.json` and `verdict.txt`; its parent contains the
`claude-existing-auth.py` probe and `verify-claude.py` independent verifier. Sources are
read only and never executed. The fixture preserves native event order, stable scrubbed
identities, sentinel framing and runtime version, with byte counts and SHA-256 hashes of
all five source files. It contains no precomputed success flags; the independent validator
checks the idle boundary and subsequent delivery chronologically.

context-guard adds the silent-subagent note above, because a hung or killed subagent never notifies, and the note reaches the parent on its next tool result, prompt or session start. There is no note for a foreground subagent: its `Agent` call holds the parent's tool call until the result is its tool result, and no recorded transcript shows a parent moving on while a foreground subagent still runs.

## Handoff write access

Handoffs live in `~/.context-guard/handoffs` (`paths.handoff_dir`), outside the project. In the
`default` permission mode Claude Code asks before every write outside the project, so each
handoff write is a prompt. With `handoff_access.enabled` (default `true`) the install adds one
allow rule to `permissions.allow` in `~/.claude/settings.json` (creating `permissions` and `allow`
when absent): `Edit(//<absolute handoff dir>/**)`, where `//` marks an absolute path and an `Edit`
rule covers Edit, Write and MultiEdit. It covers only the handoff directory, not `~/.context-guard`,
which also holds the kit and hook code. A `permissions` that is not an object or an `allow` that is
not a list is left alone during install. The rule is recorded as a grant: uninstall removes it only if the install added it (a rule that
was already present stays), plus `allow` and `permissions` when the install created them and
removing the rule empties them. When the script install and `access.py` both want the rule,
removing one passes ownership to the other and the rule stays. If `permissions` is not an object
or `allow` is not a list, uninstall reports a conflict (or `access.py` exits 2 on error) and
leaves the settings file and its record entry unchanged so the user can correct the file and
retry.

The script install includes the rule in its `settings.json` merge. A plugin user runs, once:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/claude/access.py install   # or uninstall
```

`access.py` adds the same rule under its own `claude-handoff-access` helper entry in
`~/.context-guard/installation.json`; `--dry-run` writes nothing,
`--home` acts on another home. The plugin's `SessionStart` offers it once per profile: only while
`handoff_access.enabled` is true, `settings.json` is missing or lacks the rule (an unreadable or
invalid file gets no offer), the installation record is readable and holds neither a `claude`
target with `orchestration` nor a `claude-handoff-access` helper for the profile,
and the marker `~/.context-guard/state/offers/claude-handoff-access` is missing; the hook creates
the marker only once the offer was delivered (it ranks after the handoff list and is skipped when
it does not fit whole), and `access.py install` does too. CoWork has no `settings.json` to edit; see
[distribution.md](distribution.md) for its folder permissions.

To opt out, set `"handoff_access": {"enabled": false}` in `~/.context-guard/config.json`, then run
`access.py uninstall` (plugin) or rerun `cli.py install --runtime claude` (script install), or
delete the rule by hand.

## Persistent guidance

`install`, or the plugin's `instructions.py` helper, writes the orchestration entry
(`content/policy/orchestration.md`) as the owned rule `~/.claude/rules/context-guard.md`. Ownership,
conflicts and upgrades are in [Persistent guidance](architecture.md#persistent-guidance).

Verified with Claude Code 2.1.352, for the script install and the plugin helper: the primary agent, a default
subagent and a `scout` subagent each load the entry once. With the script install it loads beside the
engineering entry, and the primary agent keeps it after `/compact`. Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` writes the owned rule `~/.claude/rules/context-guard-engineering.md`,
which references the kit's `content/engineering/*.md` by absolute path and tells the agent to read
them (plain path references, the same on every runtime). The kit lies outside every project, where
Claude Code asks before each read and denies it in non-interactive runs, so the install also adds
the allow rule `Read(//<absolute kit>/content/engineering/**)` to `permissions.allow` in
`settings.json`. It covers only that directory and is recorded as a grant like the handoff rule
([Handoff write access](#handoff-write-access)): uninstall removes it only if the install added it.

Verified natively with Claude Code 2.1.345 and 2.1.352 in non-interactive runs against a temporary
installation: the rule reaches the primary agent and a `general-purpose` subagent (each stated the
installed path without reading a file), and with the grant both read the foundations through `Read`
without a permission denial and applied conventions found only in them. Without the grant those
reads were denied. Compliance is model behaviour: an explicit instruction in the task or the
parent's brief not to read files overrides the rule.

The component also installs the `investigation`, `design`, `verification` and `review` skills as
owned files in `~/.claude/skills/<name>/SKILL.md`, the native user skills directory. A skill of your own with
one of these names is never overwritten
([conflicts and recovery](architecture.md#owned-files-conflicts-and-recovery)).

A session lists the four skills with their descriptions, and `/review`, like the other three names, loads the
installed skill. Claude Code's own review skills are named `code-review` and `security-review`. With
`CLAUDE_CODE_DISABLE_1M_CONTEXT=1` user skills are listed by name only, so the activation section of the rule is
then the only text saying when they help.
[Invocation on every runtime and what was verified](feature-registry.md#engineering-skill-discovery-and-invocation).

## Tiers

<!-- BEGIN generated: tiers -->
| tier | model | effort | call |
| --- | --- | --- | --- |
| cheap | `claude-haiku-5-5` | `low` | `haiku` |
| standard | `sonnet` | `medium` | `sonnet` |
| deep | `opus` | `high` | `opus` |
<!-- END generated: tiers -->

## Plugin

`cli.py package --runtime claude` renders a Claude plugin; its layout, CoWork limits and the
launcher are in [distribution.md](distribution.md). Use one path per machine: with both the
installed kit and the plugin, both sets of hooks fire.

- Claude Code: unzip `context-guard-marketplace-<version>.zip`, then
  `claude plugin marketplace add <dir>` and `claude plugin install context-guard@context-guard`,
  and start a new session. Claude copies the plugin to
  `~/.claude/plugins/cache/<marketplace>/context-guard/<version>/` and loads its hooks, agents and
  skills from there. A main session offers, once and with your consent,
  `sh "<plugin root>/hooks/context-guard-hook" adapters/claude/instructions.py install`, which writes
  `~/.claude/rules/context-guard.md`; without it there is no persistent guidance
  ([Persistent guidance](architecture.md#persistent-guidance)). The handoff allow rule from
  [Handoff write access](#handoff-write-access) is also offered once.
- CoWork: upload `context-guard-claude-<version>.zip` (the plugin root is the zip root). CoWork
  loads plugins only and reads no user rules, so it gets the skills, agents and hooks but not the persistent guidance.
- Verify: `claude plugin list` shows `context-guard@context-guard` enabled, `/hooks` lists its
  `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`, `PreCompact`, `PostCompact` and
  `SubagentStop` hooks, and after a prompt `~/.context-guard/state/claude/events.jsonl` ends with a `prompt`
  record.
- Update: replace the marketplace directory with the new release, then
  `claude plugin marketplace update context-guard` and
  `claude plugin update context-guard@context-guard`, and restart Claude Code. In CoWork, upload
  the new zip.
- From the `marketplace` branch ([distribution.md](distribution.md#marketplace-branch)):
  `claude plugin marketplace add <git-url|owner/repo>#marketplace`, then
  `claude plugin install context-guard@context-guard`. Update with
  `claude plugin marketplace update context-guard` and
  `claude plugin update context-guard@context-guard`, then restart; updates are detected by
  version only, so a new commit with the same version is not installed. Roll back with
  `claude plugin marketplace remove context-guard` (this uninstalls the plugin), add the
  marketplace again at `#marketplace/v<old>` or a commit SHA, and install. Old version
  directories stay in the plugin cache. Before rolling back to 0.5.0 or earlier,
  [remove the persistent guidance](architecture.md#persistent-guidance).
- Remove: run `sh "<plugin root>/hooks/context-guard-hook" adapters/claude/instructions.py uninstall` first, then `claude plugin uninstall context-guard@context-guard` (optionally
  `claude plugin marketplace remove context-guard`); in CoWork, remove the uploaded plugin.

## Unverified

- Transcript usage records are not a hook contract; a changed shape disables warnings (fail open).
- `agent_id` as the subagent marker on tool and prompt events is documented, not observed in local payloads.
- Whether the model follows the `delegation` skill's `model` authorisation despite the tool description is untested.
- Whether skills loaded before a compaction (such as `delegation`) stay available afterwards, and the size limit for re-attached skill text, are not measured; the persistent guidance keeps naming the skill.
- The automatic parent turn is measured in a native streaming session; that `SubagentStop` fires for background subagents is documented, not observed in a live hook run.
