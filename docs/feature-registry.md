# Feature registry

`core/features.py` defines capabilities that a runtime can independently lack and universal
guarantees that cannot be opted out. `adapters/registry.py` discovers declarations in
`adapters/<runtime>/adapter.py`. Each declaration names hook and mapping modules by import path,
so discovery does not load them. `hooks` is `None` for a runtime
whose hooks cannot feed the policy. Such an adapter must declare a gap for every capability that needs
hooks: all except `PERSISTENT_GUIDANCE`, `BACKGROUND_RESULT_WAKE`, `HANDOFF_ACCESS` and `ROLES`. Declarations describe current
behavior; they do not dispatch hooks. The CLI, documentation generator, recording selection and shared tests consume the
registry. Test drivers are loaded separately by tests. Source documentation and anchors are
validated by structural checks and documentation generation, separately from installed metadata.

Discovery is deterministic in alphabetical runtime order. CLI `all` selection follows this order.
A runtime directory containing `hooks.py` must also contain an adapter declaration.

## Capabilities

| ID | Contract and boundary |
| --- | --- |
| `PERSISTENT_GUIDANCE` | Deliver the orchestration and continuity entry through the runtime's native instructions ([architecture](architecture.md#persistent-guidance)). |
| `SESSION_CONTEXT` | Provide ranked handoffs and dynamic notices at session start. |
| `PROMPT_WARNING` | Deliver context warnings for prompts. |
| `PROMPT_BLOCK` | Block a prompt at the configured threshold and allow a resend. |
| `TOOL_WARNING` | Deliver tool warnings without blocking the tool. |
| `HANDOFF_REFRESH` | Request handoff refreshes and credit handoff writes through file and shell tools. |
| `COMPACTION_RECOVERY` | Rearm warning tiers and redeliver session context after compaction. |
| `SUBAGENT_BUDGET` | Deliver leaf and role-specific context budgets. |
| `SILENT_SUBAGENT_NOTE` | Notify the parent about a subagent that has gone silent. |
| `BACKGROUND_RESULT_WAKE` | Start an idle parent turn when a background result arrives. |
| `HANDOFF_ACCESS` | Configure access to handoffs outside the workspace. |
| `ROLES` | Install named delegation roles with their tier models. |
| `RUNNER` | Support the optional model-pinned runner, classifier and calibration. |

Resend, unwritten handoffs, file and shell write credit, and leaf and role budgets are scenarios
within their respective contracts, not separate opt-outs. Conformance should still exercise each
scenario. Prompt warning and blocking remain separate because a runtime may warn without blocking.
Compaction recovery includes both warning rearming and context redelivery.

## Guarantees

| ID | Universal contract |
| --- | --- |
| `HOOK_BOUNDARY` | Fail open on bad input or telemetry, pass on deadline, and emit one native response. |
| `INSTALL_PRESERVATION` | Preserve user files through install and uninstall; dry runs write nothing. |
| `DOCTOR` | Report installation health and drift. |
| `SKILLS` | Install shared skills. |
| `EVENT_LOGGING` | Record shared events, including subagent spawns. |
| `ENGINEERING` | Install the engineering foundations as natively loaded instructions that reference the kit's files, and the four engineering skills in the native skills directory, independently of orchestration. |

Guarantees are not `Feature` values and cannot be declared as gaps. `HOOK_BOUNDARY` and `EVENT_LOGGING`
describe hook processes, so they do not apply to an adapter that declares no hooks. Spawn logging is diagnostic
event logging, not the separate activity tracking needed for silence notes.

## Engineering skill discovery and invocation

Every runtime discovers the four engineering skills in `<profile>/skills/<name>/SKILL.md`. What the model sees
and how a user invokes a skill differ:

| runtime | listed to the model | explicit invocation | `/review` in the interactive interface |
| --- | --- | --- | --- |
| Claude Code | name and description; name only when 1M context is disabled | `/<name>` | the installed skill |
| Codex | name and path, no description | `$<name>` | **native command**: a review preset picker; use `$review` |
| Genie | name and description | `$<name>` | **native command**: a review preset picker; use `$review` |
| Copilot CLI | name and description | `/<name>` in the interactive interface, except `/review`; `-p "/design"` is not expanded | **native command**: runs Copilot's `code-review` agent; ask for the `review` skill in words |
| Grok Build | name and description | `/<name>` | the installed skill |

Where `/review` is native, the installed skill stays available but that command does not load it. The skills
keep one name on every runtime, and the activation section of the engineering entry names them where the
listing has no description.

**Verified** by running each runtime's own CLI on an installed profile and reading the request it sent:
Claude Code 2.1.352, Codex 0.179.0, Genie 0.6.0, Copilot CLI 1.0.129, Grok Build 2.0.25. The listing and the
loading of all four skills were checked non-interactively, on Copilot CLI through its `skill` tool. In the interactive
interface, `/review` was checked on every runtime, `$review` on Codex and Genie, and the other three `/<name>` forms on
Claude Code, Copilot CLI and Grok Build. The conformance suite checks placement only, so a runtime release can change
these behaviours without a test failing.

**Not tested:**

- whether a model chooses a skill at the right time, or a skill improves the result
  ([#61](https://github.com/SyntaxisDev/context-guard/issues/61));
- on Copilot CLI, whether a model asked for the `review` skill in words loads it rather than the native agent;
- skill access in subagents and under each runtime's default sandbox
  ([#59](https://github.com/SyntaxisDev/context-guard/issues/59));
- which skill a runtime uses when a project or another skills directory has the same name, except that Grok Build
  prefers its own copy over Claude Code's.

## Declared gaps

A gap covers a whole runtime and skips its scenarios.

Every gap has a kind (`runtime_limit`, `not_applicable`, or `not_implemented`), reason and link
to its runtime's documentation. A missing implementation is not evidence that the runtime cannot
support it. Codex, Claude and Copilot implement every catalogue capability through their native adapter
mechanisms or explicit setup helpers. Genie implements silence notes but retains runtime limits for
starting an idle parent turn and isolated model-pinned runner calls. Grok Build supports `PERSISTENT_GUIDANCE`, `ROLES` and the
guarantees that need no hooks; its hooks receive no context size and cannot add session or prompt
context, and it compacts, wakes the parent and gates writes by itself ([grok.md](grok.md#gaps)).

Copilot meets `HANDOFF_ACCESS` only through its explicit per-workspace helper: installation adds
no grant, no session offers the helper and `doctor` does not check it
([copilot.md](copilot.md#handoff-access)).

A silence note is independent of an idle parent wake: Claude, Copilot and Grok Build wake natively, Codex
uses a waker, and Genie cannot wake an idle parent. See each runtime's documentation for details and limits.
