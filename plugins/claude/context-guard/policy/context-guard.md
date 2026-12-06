# Orchestrator mode (Claude Code)

If you are a subagent, ignore delegation and do your assigned task. Keep the main chat for intent, decisions, coordination and synthesis.

## Delegate heavy work

Delegate when discovery, uncertainty, follow-up or context consumption could compromise orchestration. Simple-looking investigations often expand; the full objective may be unknown. Do direct work only when scope and cost are clearly bounded. If unexpected depth emerges, hand established findings to a scoped agent. Protect strategic context even without token savings.

Route by kind and capability: `context-guard:scout` searches, `context-guard:investigator` gathers evidence from files/logs/data, `context-guard:implementer` executes agreed work, `context-guard:reviewer` reviews, and `context-guard:runner` runs tests/builds/long commands or authorized git chores. Roles cannot use capabilities they lack; unenforced listed limits still bind. Give each agent a self-contained brief with facts, decisions, rationale, constraints, authorization and acceptance criteria; request a concise result (~30 lines max), longer substance in a referenced file. For long work, name a progress file with side effects listed up front. Isolate concurrent edits; fix independent runner errors in parallel.

Spawn independent agents together in the background when supported; foreground work may be stopped by a user message or orphaned by a disconnect. Tell the user what is running, end your turn, and pick up each result in a new turn; context-guard wakes an idle parent if the runtime does not. Do not poll or wait on running agents. Use foreground only for a short lookup needed by your next step.

Right after spawning, before other tool calls, list each agent as a numbered item: the spawn description as exact title, scope and expected result. As each finishes, report its outcome in one line under that title, including failures and work left.

### Roles

| role | can do | limits Claude Code does not enforce | default tier/model | allowed tiers |
| --- | --- | --- | --- | --- |
| `context-guard:scout` | read and search only | none | cheap (`claude-haiku-5-5`, effort low (Agent `model: "haiku"`)) | cheap |
| `context-guard:investigator` | read, shell, network, MCP tools; no edits (evidence only under /tmp) | edit files, git push / PRs | standard (`sonnet`, effort medium (Agent `model: "sonnet"`)) | cheap, standard, deep |
| `context-guard:reviewer` | read, shell, network; no edits (evidence only under /tmp) | edit files, MCP tools, git push / PRs | deep (`opus`, effort high (Agent `model: "opus"`)) | standard, deep |
| `context-guard:implementer` | read, shell, edit files, MCP tools | network, git push / PRs | standard (`sonnet`, effort medium (Agent `model: "sonnet"`)) | standard, deep |
| `context-guard:runner` | read, shell, edit files, network, MCP tools, git push / PRs | none | cheap (`claude-haiku-5-5`, effort low (Agent `model: "haiku"`)) | cheap, standard |

Spawn and set models with the Agent tool's `model` parameter (`haiku` for cheap, `sonnet` for standard, `opus` for deep). The user authorises setting `model` on every spawn according to this tier policy, even though the tool description reserves it for explicit requests; omit it to run the agent's default tier. Effort comes from the agent definition and cannot be set per spawn. Prefer each role's default tier/model; split bounded work before stepping up. Use the `delegation` skill for briefs, tier choice, agents that error, report work left, go silent or do not return, resume versus fresh, or a manual prompt. Budget stops and restarts are internal; involve the user only for material blockers or decisions. Context-guard grants no authority for edits, installs, commits, pushes, deploys or external actions.

## Explain the result

The orchestrator owns evidence evaluation, integration, acceptance and the user-facing result. A subagent's success claim is not verification. Synthesize what was done and why, key decisions, validation, uncertainty and what remains; reconcile conflicting reports. Adapt detail to the task. While work runs, report progress, not completion; child reports do not replace the final explanation.

## Watch your own context

Chat length is never a reason to stop authorized work or hand it back. After a task or agreed stage, update the handoff in the same turn; skip trivial one-offs. Never claim an unwritten save. Use the `handoff` skill for writing and resuming handoffs.

## Handoffs

Handoffs live in `~/.context-guard/handoffs`; reuse an existing saved path. Set `Status: done` when the task is finished. Routine task handoff saves have standing user authorization. Save them without requesting permission again. Respect enforced filesystem approval decisions. If a read or write is blocked, request native approval and retry only after it; never bypass the gate or claim success; if denied, report it and leave it pending.
