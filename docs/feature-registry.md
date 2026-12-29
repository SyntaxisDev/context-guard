# Feature registry

`core/features.py` defines capabilities that a runtime can independently lack and universal
guarantees that cannot be opted out. `adapters/registry.py` discovers declarations in
`adapters/<runtime>/adapter.py`. Each declaration names hook and mapping modules by import path,
so discovery does not load them. `page` names the runtime's documentation page when it is not
`docs/<runtime>.md`. `hooks` is `None` for a runtime
whose hooks cannot feed the policy. Such an adapter must declare a gap for every capability that needs
hooks: all except `PERSISTENT_GUIDANCE`, `BACKGROUND_RESULT_WAKE` and `BRIEF_ACCESS`. Declarations describe current
behavior; they do not dispatch hooks. The CLI, documentation generator, recording selection and shared tests consume the
registry. Test drivers are loaded separately by tests. Source documentation and anchors are
validated by structural checks and documentation generation, separately from installed metadata.

Discovery is deterministic in alphabetical runtime order. CLI `all` selection follows this order.
A runtime directory containing `hooks.py` must also contain an adapter declaration.

## Capabilities

| ID | Contract and boundary |
| --- | --- |
| `PERSISTENT_GUIDANCE` | Deliver the orchestration and continuity entry through the runtime's native instructions ([architecture](architecture.md#persistent-guidance)). |
| `SESSION_CONTEXT` | List the project's recent BRIEFs and deliver dynamic notices at session start ([architecture](architecture.md#at-session-start)). |
| `PROMPT_WARNING` | Deliver context warnings for prompts without blocking the prompt. |
| `TOOL_WARNING` | Deliver tool warnings without blocking the tool. |
| `COMPACTION_RECOVERY` | Rearm the reminders after compaction and point at the BRIEFs the session was using ([architecture](architecture.md#after-a-compaction)). |
| `BACKGROUND_RESULT_WAKE` | Start an idle parent turn when a background result arrives. |
| `BRIEF_ACCESS` | Open the BRIEF store, which is outside the workspace, to agents through `brief_access.enabled`. Approving a tool itself can stay a separate control of the runtime. |

Compaction recovery includes both the rearming and the pointers. Recognising BRIEF reads and writes through file and shell
tools is what the pointers rest on, not a separate opt-out; conformance exercises each.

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
describe hook processes, so they do not apply to an adapter that declares no hooks.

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

## Invoking the `brief` skill

Agents load the skill themselves, as the continuity entry asks. When a person invokes it, its default purpose is
to bring them up to speed on the work; text after the name states another purpose, as in `/brief save this`.

| runtime | script install | plugin |
| --- | --- | --- |
| Claude Code | `/brief` | `/context-guard:brief`; `/brief` alone is Claude Code's own command |
| Codex | `$brief` | `$context-guard:brief`; `$brief` alone stays plain text |
| Genie | `$brief` | `$context-guard-genie:brief`; `$brief` alone stays plain text |
| Copilot CLI | `/brief` in the interactive interface | `/context-guard:brief` in the interactive interface |
| Grok Build | `/brief` | no plugin |

Every runtime sends the model something different when a person invokes the skill than when the model loads it, and
includes the added text. The skill relies on that difference alone: context-guard does not detect invocations. A
command in the middle of a sentence on Claude Code, and `copilot -p "/brief"`, reach the model as ordinary text, so
the model decides whether to load the skill.

**Verified** by the same method as above, with Codex 0.180.0 and Grok Build 2.0.31. That a model loads the skill by
reading its file on Codex, Genie and Grok Build is inferred from their skill listings. **Not tested:** whether models
follow the guidance ([#61](https://github.com/SyntaxisDev/context-guard/issues/61)), and `/brief` in a Claude Code
session where its own command is enabled.

## Declared gaps

A gap covers a whole runtime and skips its scenarios.

Every gap has a kind (`runtime_limit`, `not_applicable`, or `not_implemented`), reason and link
to its runtime's documentation. A missing implementation is not evidence that the runtime cannot
support it. Codex, Claude and Copilot implement every catalogue capability through their native adapter
mechanisms or explicit setup helpers. Genie has a runtime limit for starting an idle parent
turn. Grok Build supports `PERSISTENT_GUIDANCE` and the
guarantees that need no hooks; its hooks receive no context size and cannot add session or prompt
context, and it compacts, wakes the parent and gates writes by itself ([grok.md](grok.md#gaps)).

Copilot meets `BRIEF_ACCESS` only through its explicit per-workspace helper: installation adds
no grant, no session offers the helper and `doctor` does not check it
([copilot.md](copilot.md#brief-access)).

Claude, Copilot and Grok Build wake an idle parent natively, Codex uses a waker, and Genie cannot wake one.
See each runtime's documentation for details and limits.
