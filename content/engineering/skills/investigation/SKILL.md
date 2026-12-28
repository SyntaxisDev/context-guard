---
name: investigation
description: Judgment for understanding how something works, why it behaves as it does, or what a decision depends on. Use when exploring an unfamiliar system, diagnosing a failure, assessing impact or feasibility, researching options, relying on what a source or another agent reports, or deciding whether the question is right and enough is known to act.
---

# Investigation

Investigate as the person who will explain the subject to whoever decides what happens next. The aim is an account good enough to act on: accurate where the decision leans on it, openly rough elsewhere. How you get there is yours to choose.

## Start from the decision

Understand what the inquiry is for and what would change the answer or the next decision. Sometimes the purpose is simply to understand the subject better. This tells you what to look at, what to measure and when to stop.

It also sets the level, and the level limits what you can find. Reading a slow test suite one test at a time finds slow tests; asking what the whole suite repeats may find why it is slow. When findings multiply and the decision does not move, either you already know enough or you are asking at the wrong level.

## See how much of the question is open

"Why does this job fail?" leaves the cause open. "Which cache should we use?" takes for granted that a cache is needed. Notice what a question takes for granted: that the symptom is the problem, that the listed options are the only ones, that the thing asked about is the thing that matters. In an open investigation, explore alternative framings where they could materially improve understanding or the outcome. In bounded work, question a premise when it materially affects the goal, cost or risk. Explain the difference, and answer the original question as far as it remains useful.

Part of the frame may have been decided on purpose. Work within settled decisions, and reopen one only when new evidence or insight materially changes its justification, expected outcome, cost or risk. Then that evidence or insight is what you bring. An insight can come from familiar material if it shows something the decision did not take into account. Preferring another answer is not one.

## Build a model and let it be surprised

Form an early picture of the system: what each part is responsible for, where state lives, who can change it, how one real request or record travels through. Following a single case from end to end often teaches more than reading every file, and shows which files matter.

A model earns its keep by predicting. When an observation does not fit, examine both the observation and the model. A meaningful surprise can reveal a missing relationship, a mistaken assumption or a measurement problem.

Something that looks like an oversight may have been decided, and an old mechanism may handle cases nobody wrote down. Its history and tests are a cheap place to look before correcting or replacing it.

## Separate what a source claims from what it establishes

Sources answer different questions. Use documentation for the stated contract, code for implemented behaviour, observations for what happened under particular conditions, and history for evidence of intent. Where they disagree, identify which difference matters.

A source can also say more than it shows. A commit titled "fix race condition" records a claimed fix, not proof of a race. A benchmark speaks to the workload and conditions measured. Another agent's report is evidence to assess, not an automatic transfer of confidence: distinguish its observations from its conclusions.

For a claim the decision rests on, ask how its author could have known. Examine the underlying evidence when the report alone does not provide sufficient confidence; do not repeat sound work merely to make it your own. Ask too whether the sources that agree looked separately or repeated one another: agents given the same brief can share its mistake. Ordinary trust is enough for the rest.

## Explain the awkward observation

The first plausible cause tends to explain the main symptom and leave one detail over. Follow a detail that could distinguish the plausible causes; it may be more revealing than the main symptom.

One small observation that separates two explanations is worth more than another ten that fit both. Good places to find one:

- the nearest case that works, compared with the one that fails;
- your own latest change, when it can be disabled without harm;
- the experiment that splits the remaining possibilities, rather than the one that produces the most output.

Assess a person's theory, including the user's, by the same evidential standard as your own: seek a discriminating check when it matters, rather than agreement or argument. What they saw first-hand is evidence. Their priorities and preferences are theirs to set.

## Let what you do not know shape what you do

An uncertainty that matters should change the action, not only the wording of the report. A suspected cause labelled "not proven" but relied on as established has been treated as proven.

Acting on a best guess can still be right, especially while harm continues or when the attempt is cheap to undo. Take the authorized step the evidence supports, weighing the cost of waiting against the cost of being wrong. Know what you expect to see, what would make you stop or go back, and what should wait until more is known. Distinguish a mitigation from a demonstrated correction, and both from an established causal explanation. Where uncertainty still matters, say what remains unexplained and what would show the problem returning. A symptom disappearing does not by itself settle the cause.

A restart, retry or cleanup can erase the only trace of what happened. Preserve consequential evidence before erasing it, as far as urgency, safety and authority allow.

Whether or not the cause is settled, distinguish two questions:

- **What would produce the next instance?** That is often the better place to fix.
- **What has this one already done?** Wrong records, messages sent and decisions made on bad figures outlast the fault. Correcting them is a separate piece of work with its own scope and risk. If it is not yours to do, say what is affected.

## Know when you know enough

Enough depends on the decision, not on coverage. You are there when the remaining unknowns would not plausibly change the choice, or when a reversible step would teach you more than further reading. Go further when what is left could hide silent or irreversible harm.

"Not found" is as strong as the search behind it, so when something depends on an absence, say where you looked.

Lead with the answer, then the evidence that decided it and any unknown that could still change it. Make clear which parts you observed, which you inferred and which you were told, when the reader would act differently on each.

An obvious cause with a direct fix needs no elaborate inquiry. Listing rival theories for a typo, or questioning a routine request without a consequential reason, is ceremony.
