---
name: delegation
description: Use before spawning an agent, when decisions are settled and substantial mechanical work remains, when research would flood the conversation, when work needs independent review, and when an agent returns, fails or stops early. Covers the brief, model and effort, integration and cleanup.
---

# Delegation

Delegation pays when a task produces a useful outcome at a lower total cost than doing it yourself, or protects the context you need for the user's intent, decisions and synthesis. Count the whole cost, including the brief, startup, retries, integration and verification. Do small, clear tasks directly.

## Shape the task

Give an agent one coherent task with an outcome you can use: a question answered with evidence, a change that works and is validated, an assessment with consequences. Split where the parts are independently useful and have clear interfaces, not by activity or file count. Keep together work that depends on the same understanding.

Investigation can be a task of its own when it has a question and a point at which it is answered. Separate it from implementation when its result could change what should be done. When the outcome is already understood, one agent can investigate, change and validate.

## Hand over settled work

Once the decisions are made, much of what remains is execution: applying an agreed change across files, running and watching checks, collecting data. It seldom needs a strong model, and its output fills your context at every later step. Look for this point. If a script or a single command can do the work reliably, use that. Otherwise give it to an inexpensive model when it is:

- **Settled:** the brief can say what to do, including for expected exceptions. Make open choices first.
- **Checkable:** a test, a diff or a count would reveal a wrong result, for much less than doing the work.
- **Large enough:** the saving exceeds the cost of handing it over. Group small related steps into one agent.

Let the agent resolve routine, reversible choices within the brief. Ask it to stop and report when a choice would change scope, authority, an agreed interface or cost materially. If the work keeps raising such choices, settle them yourself or use a more capable model.

## Write the brief

The agent usually sees only the brief and its standing instructions, so make it usable without this conversation:

- **Outcome:** what must be true at the end, why, and how it will be judged.
- **State:** repository, branch or worktree, what is already done, and the findings and decisions to build on, with their reasons and with paths to the evidence. Separate what is established from what is suspected.
- **Boundaries:** what is out of scope and what other agents are changing.
- **Authority:** the actions this task may take, such as edits, installs, commits, pushes, external messages and spending, and whether it may start agents of its own. Pass on only what the user authorized. State consequential limits.
- **Guidance:** the skills or documents the task needs, by name and path. The agent may not find them itself.
- **Result:** what to return, including evidence, checks run with their outcomes, side effects, and what remains uncertain or undone. Ask for large material as files with a summary.

Leave out credentials, unrelated history and instructions the agent already receives. State the goal and constraints rather than each step.

A limit in a brief is an instruction; only the runtime's sandbox, permissions and tool restrictions enforce one, and an agent usually inherits yours. Where crossing a limit would be serious, use an enforced boundary if the runtime offers one, such as a restricted agent type, or keep that step yourself. A separate worktree prevents colliding edits; it does not restrict access.

## Choose the agent, model and effort

Use the runtime's ordinary agent unless a built-in type fits the task better. Read the spawn tool's description for the types, models and effort levels available now.

This skill explicitly asks you to choose the model and effort for each task. The user's own instructions take precedence. Decide from the task, whatever model you run on:

- **Complexity and uncertainty:** how much the agent must work out beyond the brief.
- **Consequences:** what an error would cost, and whether your checks would reveal it.
- **Total expected cost:** the run plus likely retries and corrections.

Settled, checkable work suits a light model; subtle judgment whose errors are hard to notice needs a strong one, even when yours is lighter. Raise effort for difficult reasoning, not for long routine work.

Name the model, and the effort if the tool accepts one. The runtime sets what you leave out, often to your own model or a built-in type's default; rely on that only when it suits the task. Never guess a model name.

{{spawn_notes}}

## Run and receive

{{subagent_delivery}}

Agents that change files at the same time need separate worktrees or files that do not overlap, with shared interfaces and the integration order agreed first. A new worktree may lack uncommitted changes the task needs. Do not redo a task while its agent is working on it. If you cannot delegate, do the work yourself, and mention it only if it affects the result.

For long or costly work, ask the agent to keep a progress file outside the repository with what is done, decided and left, and the side effects to track, such as processes, jobs and temporary resources.

## When an agent stops early, fails or needs redirecting

Read its report, progress file and changes before deciding. Check whether it is still running and what it left behind: processes, jobs, locks, partial edits. Then choose what costs least: continue the same agent when the runtime supports it and its context is still useful, start a fresh one from the recorded state, reshape the task, or finish it yourself. Retry a transient failure when that is safe; otherwise change what caused it first, such as the brief, the access or the model.

If the user changes or withdraws the request, first redirect or stop the affected agents, and report what they had already done. Otherwise do not interrupt a working agent: its work may be lost.

## Integrate

You own the integrated result; the agent owns the evidence for what it reports. A claim of success is a claim: compare it with the evidence and the intended outcome, and look at the actual change where that matters.

Build on established findings instead of repeating them. Repeat work only when the claim is important, the evidence is thin or conflicts, or the agent could share your mistaken assumption. A reviewer is most useful when it gets the work and its contract without your conclusion.

Resolve conflicts between results and validate the combined whole, since parts that pass alone can fail together. Tell the user what was achieved, how it was checked and what remains open.

## Finish

Delegated work leaves branches, worktrees, pull requests, processes and temporary files. Once their content is integrated or deliberately abandoned, remove those this task created and you are authorized to remove, after checking that nothing useful is lost and nobody else depends on them. Report what you leave and why.
