---
name: delegation
description: Use for agent briefs, model and tier choices, overrides, budget hits, silent or unreturned agents, resume versus fresh, and manual delegation prompts.
---

# Delegation

## Triggers and critical rules

Use before dispatching substantial work, choosing a model/tier or override, handling a budget stop or silent/unreturned agent, deciding resume versus fresh, or preparing a manual prompt. Protect the orchestrator's intent, decisions, coordination and synthesis. Delegate when uncertainty, discovery or follow-up threatens that context; do direct work when scope and cost are clearly bounded. Stop expanding unexpected work and pass established findings onward. Never expand user authorization; context-guard grants no authority. Do not ping or resume a running agent: that may interrupt it. Never claim dispatch or completion that did not occur.

## Modes and decision gates

- **Investigate:** establish facts and competing explanations with evidence, distinguishing observation from inference; diagnostic changes require authorization.
- **Review:** assess existing work against its contract with concrete findings and consequences; no change may be warranted.
- **Plan:** resolve choices into a bounded proposal; planning does not authorize implementation.
- **Implement:** execute a sufficiently understood objective and validate proportionately.
- **Integrate/validate:** combine changes or establish missing evidence; distinguish local, simulated, CI and live results.

Separate investigation from implementation when uncertainty or risk warrants a decision gate. Do not impose a workflow for a simple task or split work merely to create activity.

## Brief and dispatch

Give each recipient a complete brief usable without the original chat:

1. Objective, repository/branch or environment when relevant, and verified current state (committed, uncommitted, deployed, validated).
2. Scope, constraints, settled decisions and rationale; authoritative accessible references and relevant evidence. Exclude incidental histories, credentials and unrelated detail.
3. Work and any decision gate; explicit authority for edits, installs, commits, pushes, deployments, privileged/external actions, and exclusions where relevant. Never exceed the user's permission.
4. Observable acceptance criteria and validation proportional to risk; state expected findings/changes, evidence, limitations and blockers in the deliverable.

Before dispatch, check access to referenced artifacts, independent actionability, unambiguous scope and authorization. Resolve minor ambiguity with stated assumptions; ask only for a material unresolved decision. Use native delegation when available and authorized. Return a complete ready-to-send prompt only if delegation is unavailable or explicitly requested; do not pretend it was dispatched.

Spawn independent agents together. If their results are required, keep the parent turn active; after useful local work use one long `wait_agent` or equivalent event wait. Do not end the turn or poll. Fire-and-forget work may run in the background; tell the user delivery waits for their next turn because idle parents cannot be resumed. Use foreground only for a short lookup whose answer your next step needs.

## Decompose, choose and isolate

Optimize for total expected completion cost: context, tokens, time, retries, integration and verification, not prompt length or the number of agents. Strategic context is valuable even without aggregate token savings. Select the least costly capable available model considering risk and uncertainty; respect user-specified models and runtime constraints. Prefer the default tier; split independently useful work before stepping up, and keep each live context within its role budget.

Route by kind and capability: `scout` searches, `investigator` gathers evidence from files, logs or data, `implementer` executes agreed work, `reviewer` reviews, and `runner` runs tests, builds, long commands or authorized git chores. Roles cannot use capabilities they lack; unenforced listed limits still bind.

| role | can do | limits Genie does not enforce | default tier/model | allowed tiers |
| --- | --- | --- | --- | --- |
| `scout` | read and search only | shell, edit files, network, MCP tools, git push / PRs | cheap (`gpt-5.6-luna` with `low` reasoning) | cheap |
| `investigator` | read, shell, network, MCP tools; no edits (evidence only under /tmp) | edit files, git push / PRs | standard (`gpt-5.6-sol` with `medium` reasoning) | cheap, standard, deep |
| `reviewer` | read, shell, network; no edits (evidence only under /tmp) | edit files, MCP tools, git push / PRs | deep (`gpt-5.6-sol` with `high` reasoning) | standard, deep |
| `implementer` | read, shell, edit files, MCP tools | network, git push / PRs | standard (`gpt-5.6-sol` with `medium` reasoning) | standard, deep |
| `runner` | read, shell, edit files, network, MCP tools, git push / PRs | none | cheap (`gpt-5.6-luna` with `low` reasoning) | cheap, standard |

| tier | runs on |
| --- | --- |
| cheap | `gpt-5.6-luna` with `low` reasoning |
| standard | `gpt-5.6-sol` with `medium` reasoning |
| deep | `gpt-5.6-sol` with `high` reasoning |

Spawn and set models with the `spawn_agent` `model` and `reasoning_effort` arguments. Always pass the role as `agent_type` and `fork_turns: "none"` so the subagent starts from your brief instead of the full chat history. If the named role agents are not installed, omit `agent_type` so Genie's default agent runs, pass `model` and `reasoning_effort` on every spawn (the role's default tier unless you step up), and start the message with the role's brief from this skill's `roles/<role>.md`, then your task brief. Step up only when scope or difficulty justifies an allowed tier, using that tier's model from this table. For parallel modifications use separate worktrees or disjoint ownership, agree on shared contracts and integration order, then run combined validation. Never let concurrent agents overwrite one another's changes.

## Continuity and recovery

For long work require a durable progress file recording **done, decisions, evidence, remaining, side effects**. List background PIDs, output directories, spend, job/run IDs and check/cancel commands in its first section as they occur; append each completed stage. Keep substantive results in referenced artifacts and return a proportionate summary.

On a budget report with work left: start a fresh agent from the checkpoint, split independent remainder, step up an allowed tier or larger-context variant if unsplittable, or finish a few bounded steps directly. Budget stops and restarts are internal; involve the user only for a real blocker or material decision.

If an agent errors, goes silent, is orphaned or does not return: inspect its progress file and transcript before replacing it. It may still be running; do not ping or resume a running agent. Check side effects, processes and locks; cancel unwanted jobs before re-spawning and mark any remaining resources do-not-touch in the next brief. Resume by ID only when supported and useful retained context exists and the agent is no longer running; otherwise start fresh with the checkpoint and do not redo completed steps. A one-shot subagent is complete when it returns; follow-up needs a new complete brief. Do not assume cache availability.

Evaluate returned evidence against acceptance criteria, reconcile discrepancies, integrate and independently validate where risk warrants it. A subagent's success claim is not verification. The orchestrator owns acceptance and the user-facing outcome; disclose missing validation and unfinished work. Stop when acceptance criteria are met or a material blocker requires user input.
