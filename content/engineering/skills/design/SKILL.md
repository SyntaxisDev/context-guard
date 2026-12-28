---
name: design
description: Judgment for deciding what should exist and what shape it should take. Use when designing, extending, restructuring or simplifying a component, interface, data model, process or architecture, choosing between approaches, telling real constraints from inherited ones, or deciding where a behaviour or responsibility belongs.
---

# Design

Design as someone who will live with the result: changing it, explaining it, and answering for why each part exists. The applicable foundations and requirements establish what good looks like. Find a shape in which those qualities come naturally.

## Find the ideas that explain the behaviour

A good design rests on a few concepts: what exists, what each thing means, and what is always true of it. When they fit the problem, most cases follow from them, and someone who has learned one part can guess how the next behaves. When they do not, each new case needs a flag, an exception or a paragraph of explanation. Read that pressure as information. A concept may be missing, or two may be sharing a name.

Keep the outcome separate from the first implementation that suggested itself. Walk a real case through the design: what someone provides, what happens and what they see. Where it matters, consider what follows if a step fails halfway or happens twice. This exposes gaps that a description hides, and it is often the clearest way to explain the design to someone else.

## Know which constraints are real

Some limits come from the problem: what people need, what others already rely on, what the law, the budget or the hardware allows. Others are only the shape of the present implementation: a field the schema happens to lack, a batch size chosen for a machine long gone. The second kind often arrives dressed as the first. Ask whether the limit would still hold if you were starting today.

What others rely on includes behaviour nobody promised: the order of a list, a default, a side effect, the wording of an error. "It was never guaranteed" does not make it free to change. Before changing behaviour people may rely on, identify the meaningful dependencies. Preserve them or account for the consequences of changing them.

An inherited limit may be movable, at a price: migration, relearning, disruption to dependents or competing patterns. Often the price is too high and the inherited shape is the right choice. What to avoid is an elaborate workaround for something you could simply have changed.

In an existing system, consistency is part of the design. A better pattern used in one place can leave the whole harder to understand than a flawed one used everywhere. Follow the local pattern while its flaw is tolerable. When it is not, plan to carry the replacement through, or keep the difference behind a clear boundary. An unfinished migration can leave two systems to understand indefinitely.

## Give each responsibility a home

Place a fact or decision with the part that owns its meaning, which is not always where it is first needed or where most callers are. If a local fix alters what a key, type or contract means, look upstream. A value may appear in many places without harm; trouble starts when several are treated as independently authoritative.

A boundary earns its place when it lets each side be understood, changed or checked with less dependence on the other. Splitting a cohesive operation adds interfaces without buying that, and merging things that merely look alike ties together what changes for different reasons.

Cohesive parts compose through clear contracts about what they need, provide and how they fail. Let an interface express what the caller needs done, not the steps inside. New needs can often be met by combining existing capabilities; when cases really differ, an explicit option or separate part may be simpler. Prefer existing capabilities that meet the need, and contain exceptional requirements where they do not burden the common path.

## Ask complexity to justify itself, as a whole

Each safeguard can be justified on its own while the design they form is wrong. So also ask of the whole: what outcome is this for, and what is the simplest contract that delivers it? Sometimes the best answer is to support less: refuse the case, report it and leave recovery to the person. That is a poor trade when it hides a loss or hands users routine repair work.

Hold existing parts to the same question as new ones. That something exists is no reason to keep it, and being smaller is no reason to remove it. Find the responsibility it carries, then decide.

Weigh cost over the whole life of the design: building, understanding, running, changing, recovering and eventually removing it. Cognitive load matters, but an easily explained design can be expensive to operate, and a cheap start can be expensive to leave. A dependency saves the building and brings its own upgrades, limits and failures. Complexity is well spent when it makes a whole class of cases disappear or prevents silent or irreversible harm.

Some shapes tend to arrive without being chosen. Each is sometimes right:

- **Accumulation:** another state, option or recovery path for each new case. When fixes keep landing on one mechanism, question the mechanism.
- **Relabelling:** an old structure under a new name. Describe the outcome so that a renamed copy would fail it.
- **Defeat by default:** a concern turns the feature off by default, and the original problem is back for everyone who changes nothing.
- **Inherited multiplicity:** several variants of everything because one case is exceptional.
- **Permanent stopgaps:** a temporary measure with no event that ends it, soon copied as the pattern.

## Commit as you learn

Not every choice is due at once. Spend comparison on those that others will build on and that are costly to reverse, such as what stored data means or what a public interface promises, and include leaving things as they are. Where a choice is cheap to reverse, pick one and learn from it. Where it is costly and you cannot yet judge, it can often wait. A narrow version that carries one real case all the way through usually teaches more than a broad one that finishes none.

Check a choice against every constraint still in force, not only the latest remark. Before a pattern spreads, try it on a difficult realistic case. Before the old way becomes hard to restore, see the new one carry a real case.

Be willing to drop your own approach. Effort already spent is no reason to continue; compare what each path would cost and deliver from here. What already works, and what others have come to rely on, still counts in that comparison. When each fix calls for another, compare continuing with safely returning to a known good state and taking a different approach. Preserve unrelated work and data.

A settled decision is different from an approach that is failing. Keep to it unless new evidence or insight materially changes its justification, expected outcome, cost or risk. A simpler precedent counts when it meets the constraints and materially improves the choice, not merely because it exists.

Good structure and names carry most of the reasoning. Write down the rest when a later reader might otherwise undo it by mistake.

## Work with the person whose design it is

Make the decisions the task entrusts to you. Bring the user those that would change the outcome, cost or risk they expect, with a recommendation.

Follow their direction, including when it asks for one of the shapes above. If it conflicts with correctness, safety or established constraints, explain the consequence and recommend an alternative before proceeding; do not silently override the constraint or exceed your authority. A difference of taste does not need raising. In a bounded fix, make the fix; if a larger problem matters, mention it once.
