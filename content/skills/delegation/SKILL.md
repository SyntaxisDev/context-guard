---
name: delegation
description: Use before delegating substantial work, and when decisions are settled and mechanical execution remains. Covers the brief, model and effort, parallel agents, agents that fail or stop early, integration and cleanup.
---

# Delegation

Delegation pays when a task produces a useful outcome at a lower total cost than doing it yourself, or protects the context you need for the user's intent, decisions and synthesis. Count the whole cost: preparing the brief, the agent's startup, coordination, retries, integration and verification, as well as tokens and time. When a task is small and clear, do it directly.

## Shape the task

Give an agent one coherent task with an outcome you can use: a question answered with evidence, a change that works and is validated, an assessment with consequences. Split where the parts are independently useful and have clear interfaces, not by activity, file count or expected length. Keep together work that depends on the same understanding; handing it over in pieces means paying for that understanding again.

Investigation is a legitimate task of its own, when it has a question and a point at which it is answered. Separate it from implementation when its result could change what should be done. When the outcome is already understood, one agent can investigate, change and validate.

## Hand over settled work

Once the decisions are made, much of what remains is execution: applying an agreed change across files, running and watching checks, collecting data. It seldom needs the model that made the decisions, and its output fills your context at every later step. Look for this point, and give it to a less expensive model when it is:

- **Settled:** the brief can say what to do, including for expected exceptions. Make open choices first.
- **Checkable:** a test, a diff or a count shows whether it was done right, for much less than doing it.
- **Large enough:** the saving exceeds the agent's startup, your brief, and reading and checking the result. Group small related steps into one agent.

Ask the agent to stop and report any choice the brief does not settle. If the work keeps raising questions, settle them yourself or use a more capable model.

## Write the brief

The agent usually sees only the brief and its standing instructions, so make the brief usable without this conversation:

- **Outcome:** what must be true at the end, why it matters, and how it will be judged.
- **State:** repository, branch or worktree, what is already done, and the findings and decisions to build on, with their reasons and with paths to the evidence. Say what is established and what is only suspected.
- **Boundaries:** what is out of scope and what other agents are changing.
- **Authority:** the actions this task may take, such as edits, installs, commits, pushes, external messages and spending. Pass on only what the user authorized. State the consequential limits explicitly.
- **Guidance:** the skills or documents the task needs, by name and path. Do not assume the agent will find or load them.
- **Result:** what to return, including evidence, checks run with their outcomes, side effects, and what remains uncertain or undone. Ask for large material as files with a summary.

Leave out credentials, unrelated history and instructions the agent already receives. Prefer stating the goal and constraints to prescribing each step.

A limit in a brief is advisory: the agent is asked to follow it, and nothing prevents it from doing otherwise. Sandboxes, permissions and tool restrictions are enforced by the runtime, and an agent usually inherits yours. Where crossing a limit would be serious, use an enforced boundary if the runtime offers one (a restricted agent type, a sandbox, a narrower permission mode), or keep that step yourself. A separate worktree prevents colliding edits; it does not restrict access.

## Choose the agent, model and effort

Use the runtime's ordinary agent unless a built-in type fits the task better. Read the spawn tool's own description for the types, models and effort levels available now.

This skill explicitly asks you to choose the model and effort for each task, within the user's instructions:

- Use a lighter model or lower effort for settled, checkable work. Name it: omitting the model usually means paying for yours.
- Inherit your own when the task needs judgment like yours.
- Use a stronger model or higher effort when the task needs judgment, errors would be costly or hard to notice, or a weaker attempt has failed for lack of capability.
- Compare expected totals, not prices. A cheap run that must be repeated or corrected is not cheap.
- When you name a model, also name the effort if the tool accepts one. A different model may otherwise run at its own default effort instead of yours.
- A built-in agent type may set its own model or effort when you name none. Check that its defaults suit the task, or name both.

{{spawn_notes}}

## Run and receive

{{subagent_delivery}}

Agents that change files at the same time need separate worktrees or files that do not overlap, with shared interfaces and the integration order agreed first. Do not redo a task while its agent is working on it. Never claim that work was dispatched, finished or verified when it was not. If you cannot delegate here, say so, and offer the brief as a prompt only if that helps the user.

For long or costly work, ask the agent to keep a progress file with what is done, decided and left, and the side effects to track, such as processes, jobs and temporary resources.

## When an agent stops early or fails

Read its report, progress file and changes before deciding. Find out whether it is still running and what it left behind: processes, jobs, locks, partial edits. Then choose what costs least from here: continue the same agent when the runtime supports it and its context is still useful, start a fresh one from the recorded state, reshape the task, or finish it yourself. Change something before retrying; the same brief under the same conditions tends to fail the same way. Interrupting an agent that is still working can lose its work.

## Integrate

You own the integrated result; the agent owns the evidence for what it reports. A claim of success is a claim: compare it with the evidence and the intended outcome, and look at the actual change where that matters.

Build on established findings instead of repeating them. Repeat work deliberately when independence is the point: the claim is important, the evidence is thin or conflicts, or the agent could share your mistaken assumption. A reviewer is most useful when it gets the work and its contract without your conclusion.

Resolve conflicts between results rather than averaging them, and validate the combined whole, since parts that pass alone can fail together. Tell the user what was achieved, what was checked and how, and what remains open.

## Finish

Delegated work leaves branches, worktrees, pull requests, processes and temporary files. Know which ones this task created. Once their content is integrated or deliberately abandoned, remove those you are authorized to remove, after checking that nothing useful is lost and nobody else depends on them. Report what you leave and why. Leave anything the task did not create alone.
