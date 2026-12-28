# Claude Code

Shared behaviour is in [architecture.md](architecture.md). This page lists only what differs.

## Configuration directory

Every `~/.claude` path below uses `CLAUDE_CONFIG_DIR` when set. The adapter accepts an
absolute path or expands a leading `~/` against the selected user home; an empty value
uses `<home>/.claude`. Other relative paths are rejected by installation commands, and
hooks fail open. The script installer, plugin BRIEF access helper and permission
checks all use this directory. Transcript reads use the paths supplied in hook payloads.

Use the same environment when installing, checking or uninstalling each profile. Each resolved
config directory is its own target in `~/.context-guard/installation.json`, with its own
ownership; setup-offer markers of an alternate directory append a stable 32-character hash of its
resolved path. BRIEFs, hook state and the kit remain shared under `~/.context-guard`; removing
one profile keeps the kit while another profile is installed, and `update --apply` reinstalls
every recorded profile. `--home` selects the user home, not the Claude configuration directory.
For isolated checks, unset `CLAUDE_CONFIG_DIR` or set it to a temporary directory.

| item | Claude Code |
| --- | --- |
| Telemetry | Tail of the session transcript JSONL: latest main-context assistant input usage (cache tokens included, output excluded). The window comes only from the configured `context_windows` patterns (model id to window); the compaction reminder never comes for a model no pattern matches. |
| Events | `SessionStart`, `UserPromptSubmit`, `PostToolUse` (matcher `*`), `PostCompact` in `~/.claude/settings.json` (merged; left as is when it already holds exactly these groups). `PostCompact` only marks the transcript up to then as compacted, so usage recorded before it is discarded and the reminders rearm. |
| Subagent detection | `agent_id` on `UserPromptSubmit`/`PostToolUse`. `agent_type` alone is not enough (also set for `--agent` sessions). |
| Channel | Persistent guidance in the owned file `~/.claude/rules/context-guard.md` ([Persistent guidance](architecture.md#persistent-guidance)); the BRIEF list through `SessionStart` `additionalContext`; after a compaction, which Claude Code reports as `SessionStart` with `source: compact`, the BRIEFs the session was using instead. Context is composed whole within `context_budget` (`session_bytes` for session context, `note_bytes` for prompt and tool notes) and never clipped. Claude Code 2.1.311 caps each hook output string at 10,000 UTF-16 code units, not configurable; a longer one is saved to a file and the model gets only the path and a 2,000-unit preview (measured against a local mock endpoint). The budgets are context-guard limits; the shipped defaults (9000 and 2000) stay below that native cap, and a configured budget above 10,000 bytes is not capped by configuration, so context larger than 10,000 units reaches the model only as that path and preview. |
| Reminders | `hookSpecificOutput.additionalContext` of `UserPromptSubmit` or `PostToolUse`, logged as `note` and `note_delivered`. |
| Delegation | The Agent tool takes `subagent_type`, `model` and `effort`. Its description reserves `model` and `effort` for explicit requests, so the rendered `delegation` skill states that the orchestration entry, when it is loaded, is that request. A `fork` agent ignores both without an error. When a call names a model without an effort, the agent does not take the parent's effort. A spawn is logged as `subagent_spawn` with the values the call states. |
| Transcripts | `~/.claude/projects/<project-slug>/<session-id>.jsonl`. |

## How the orchestrator is woken

Claude Code wakes the parent natively. When a background subagent stops, it queues a `<task-notification>` (status, summary, result) and a subagent hand-back message; if the parent's turn has ended, Claude Code starts a new parent turn with them, without a user message, and mid-turn it delivers them at the next tool result. In recorded transcripts a parent turn ended (`stop_hook_summary`), a hand-back or `<task-notification>` arrived seconds to minutes later, and the next record was the parent's own reply. A one-shot process (`claude -p`) waits only a limited time for agents still running after its last turn, then discards their unfinished work. The `delegation` skill's runtime notes state both.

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

## BRIEF access

BRIEFs live in `~/.context-guard/briefs` (`paths.brief_dir`), outside the project. In the `default` permission mode
Claude Code asks before every write outside the project and before running the `brief` command, so each save is a prompt.
With `brief_access.enabled` (default `true`) the install adds three allow rules to `permissions.allow` in
`~/.claude/settings.json` (creating `permissions` and `allow` when absent):

| rule | allows |
| --- | --- |
| `Edit(//<absolute store>/**)` | saving with `Edit`, `Write` and `MultiEdit`; `//` marks an absolute path |
| `Read(//<absolute store>/**)` | reading BRIEFs |
| `Bash(<command> *)` | the `brief` command exactly as the skill names it, with any arguments |

They cover the store and that one command, not `~/.context-guard`, which also holds the kit and hook code. Measured with
Claude Code 2.1.352 in the `default` mode: the command's rule also covers a call whose text arrives through a quoted
heredoc, which is how the skill creates a BRIEF. A skill's `allowed-tools` needs an approval of its own, so the skill
declares none.

A `permissions` that is not an object or an `allow` that is not a list is left alone during install. Each rule is
recorded as a grant: uninstall removes only those the install added (a rule that was already present stays), plus `allow`
and `permissions` when the install created them and removing the rules empties them. When the script install and
`access.py` both want a rule, removing one passes ownership to the other and the rule stays. If `permissions` is not an
object or `allow` is not a list, uninstall reports a conflict (or `access.py` exits 2 on error) and leaves the settings
file and its record entry unchanged so the user can correct the file and retry.

The script install includes the rules in its `settings.json` merge. A plugin user runs:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/claude/access.py install   # or uninstall
```

**Run it again after each plugin update.** The `brief` command is inside the plugin's versioned directory, so an update
changes its path and the old rule no longer matches; until then Claude Code asks before each run of the command. The
rules for the store keep working.

`access.py` keeps the rules under its own `claude-brief-access` helper entry in `~/.context-guard/installation.json`,
creates the store, and removes the rule that an earlier version's `claude-handoff-access` helper added; `--dry-run`
writes nothing, `--home` acts on another home. The plugin's `SessionStart` offers it once per profile: only while
`brief_access.enabled` is true, `settings.json` is missing or lacks one of the rules (an unreadable or
invalid file gets no offer), the installation record is readable and holds neither a `claude`
target with `orchestration` nor a `claude-brief-access` helper for the profile,
and the marker `~/.context-guard/state/offers/claude-brief-access` is missing; the hook creates
the marker only once the offer was delivered (it ranks after the BRIEF list and is skipped when
it does not fit whole), and `access.py install` does too. The offer is not repeated after a plugin update. CoWork has
no `settings.json` to edit; see [distribution.md](distribution.md#claude-cowork) for its folder permissions.

To opt out, set `"brief_access": {"enabled": false}` in `~/.context-guard/config.json`, then run
`access.py uninstall` (plugin) or rerun `cli.py install --runtime claude` (script install), or
delete the rules by hand.

Claude Code 2.1.352 also has a built-in `/brief`, which toggles a display mode and is offered only to some accounts. On
an account without it, `/brief` runs this skill. Which of the two runs where both exist has not been observed; the agent
can load the skill from its description either way.

## Persistent guidance

`install`, or the plugin's `instructions.py` helper, writes the orchestration entry
(`content/policy/orchestration.md`) as the owned rule `~/.claude/rules/context-guard.md`. Ownership,
conflicts and upgrades are in [Persistent guidance](architecture.md#persistent-guidance).

Verified with Claude Code 2.1.352, for the script install and the plugin helper: the primary agent, a default
subagent and a custom-agent subagent each load the entry once. With the script install it loads beside the
engineering entry, and the primary agent keeps it after `/compact`. Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` writes the owned rule `~/.claude/rules/context-guard-engineering.md`,
which references the kit's `content/engineering/*.md` by absolute path and tells the agent to read
them (plain path references, the same on every runtime). The kit lies outside every project, where
Claude Code asks before each read and denies it in non-interactive runs, so the install also adds
the allow rule `Read(//<absolute kit>/content/engineering/**)` to `permissions.allow` in
`settings.json`. It covers only that directory and is recorded as a grant like the BRIEF rules
([BRIEF access](#brief-access)): uninstall removes it only if the install added it.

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

## Plugin

`cli.py package --runtime claude` renders a Claude plugin; its layout, CoWork limits and the
launcher are in [distribution.md](distribution.md). Use one path per machine: with both the
installed kit and the plugin, both sets of hooks fire.

- Claude Code: unzip `context-guard-marketplace-<version>.zip`, then
  `claude plugin marketplace add <dir>` and `claude plugin install context-guard@context-guard`,
  and start a new session. Claude copies the plugin to
  `~/.claude/plugins/cache/<marketplace>/context-guard/<version>/` and loads its hooks and
  skills from there. A main session offers, once and with your consent,
  `sh "<plugin root>/hooks/context-guard-hook" adapters/claude/instructions.py install`, which writes
  `~/.claude/rules/context-guard.md`; without it there is no persistent guidance
  ([Persistent guidance](architecture.md#persistent-guidance)). [BRIEF access](#brief-access) is also offered once.
- CoWork: upload `context-guard-claude-<version>.zip` (the plugin root is the zip root). CoWork
  loads plugins only and reads no user rules, so it gets the skills and hooks but not the persistent guidance.
- Verify: `claude plugin list` shows `context-guard@context-guard` enabled, `/hooks` lists its
  `SessionStart`, `UserPromptSubmit`, `PostToolUse` and `PostCompact`
  hooks, and after a prompt `~/.context-guard/state/claude/events.jsonl` ends with a `prompt`
  record.
- Update: replace the marketplace directory with the new release, then
  `claude plugin marketplace update context-guard` and
  `claude plugin update context-guard@context-guard`, and restart Claude Code. If you set up
  [BRIEF access](#brief-access), run its command again from the new plugin directory. In CoWork, upload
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
- Remove: run `instructions.py uninstall` and `access.py uninstall` first, each through `sh "<plugin root>/hooks/context-guard-hook" adapters/claude/<file>`, then `claude plugin uninstall context-guard@context-guard` (optionally
  `claude plugin marketplace remove context-guard`); in CoWork, remove the uploaded plugin.

## Unverified

- Transcript usage records are not a hook contract; a changed shape disables warnings (fail open).
- `agent_id` as the subagent marker on tool and prompt events is documented, not observed in local payloads.
- Explicit `model` and `effort` were applied to a `general-purpose` agent in Claude Code 2.1.352 (`claude -p`). A parent usually makes that choice on its own, but not reliably: in trial runs every parent that delegated named both, while in an earlier live run one named neither and did not load the `delegation` skill.
- Whether skills loaded before a compaction (such as `delegation`) stay available afterwards, and the size limit for re-attached skill text, are not measured; the persistent guidance keeps naming the skill.
- Whether a permission mode other than `default` asks before a BRIEF save is not measured.
- The automatic parent turn is measured in a native streaming session, not in an interactive terminal.
