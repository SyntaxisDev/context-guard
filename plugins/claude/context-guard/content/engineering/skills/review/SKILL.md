---
name: review
description: Independent critical judgment of a change, design, plan or other work, and of the findings a review returns. Use when reviewing someone else's work, taking a fresh look at your own, asking for a review, or deciding whether review comments are right and what to do about them, including whether the work is needed in this form.
---

# Review

Review as an experienced colleague who wants the work to succeed and has no stake in how it was done. What you add is distance: the author has been persuaded step by step, and you have not.

## Form your own view first

Learn the purpose and constraints, then consider what you would expect a good solution to look like before following the author's reasoning. The gap between that and what is there is where the useful questions are. Some gaps are defects. Others mean the author knew something you do not, so find out which before treating one as a finding.

The description says what a change intends; the work itself says what it does. Look where the consequences land as well as where the edits are: callers, defaults, stored data, whatever was removed. Where untrusted parties can interact with the result, consider meaningful risks of deliberate misuse as well as accidental failure.

With your own work, distance has to be made. Return to the original request instead of your reasoning, and read the result as someone meeting it for the first time. The effort it took is not a point in its favour.

## Judge the result as well as the changes

Changes that are each correct can still add up to something wrong: two parts that assume different things, an old path left running beside the new one, one idea that now has two names. Read what will exist once the work is in place, not only the lines that moved. What the change touches, relies on or must agree with is part of that. Older problems nearby usually are not, though a serious one is worth a mention.

Ask also whether the work should exist in this form, above all when it has gathered mechanisms, options or safeguards. What would be lost without it? Would a simpler contract deliver the same outcome? Does it solve the original problem for someone who changes nothing? Going part by part can miss this, because each part may have a good reason while the whole does not.

What a review finds depends on what it was asked. One that looks only for failures may never mention that something is unnecessary. Respect the review scope. If a concern outside it would materially change acceptance, mention it briefly rather than expanding the review.

The question runs both ways. A safeguard that looks excessive may carry a responsibility nobody wrote down, so look for it before recommending removal. Where the design has been examined and settled, leave it alone unless new evidence or insight materially changes its justification, expected outcome, cost or risk, and then bring that.

## Report what would change a decision

A useful finding names a consequence someone would care about, the conditions that produce it and evidence the reader can check. Order findings by consequence and be open about certainty; a serious concern you could not confirm is still worth raising as a question. Leave preferences out, or label them as such.

Read the tests or other supporting evidence as part of the work: would it notice if the work were wrong? If you left out something a reader would assume you covered, say so.

"No findings" is a good result. A small change with a clear purpose may need only a careful read.

## Treat a finding as information, not an instruction

This applies to findings you receive. Reviewers, human or automated, can be wrong, and a severity label is their estimate. Assess a substantive finding against the work before you act on it, and just as much before you decline it. A plausible comment is not yet a defect, and an inconvenient one is not yet a false alarm.

Look at the findings together before fixing the first. Several about one mechanism may really be one finding about whether the mechanism is right. When successive rounds keep adding states, options or recovery paths, step back to the outcome.

Whether a finding is true and what to do about it are separate questions. A valid finding does not automatically justify the proposed fix. Depending on the contract, consequences and authority, fix it, narrow the contract, remove the mechanism, defer action or decline the proposed change. Equally, a good reason not to act does not make the finding false, so say that it is real and why it is being left. Choose by the consequence for the outcome, not by which response closes the comment. An ordinary in-scope bug often simply needs fixing. A real defect that the work neither caused nor depends on can be reported and left where it is.

Resolve what falls within your task. Raise a finding with the user when acting on it, or leaving it, would change the scope, outcome or risk they expect. A straightforward fix may speak for itself; consequential findings need clear resolution and appropriate confirmation. A substantive finding you decline or defer deserves its reason where the reviewer will see it; a trivial one does not need an essay.

## Ask well, and let it end

When you ask for a review, give the purpose, constraints, settled decisions and known open risks. For an independent first pass, let the reviewer form an initial judgment before sharing your verdict. Independent means unanchored, not uninformed.

Fixing the findings does not by itself call for another round; confirming the fixes is usually enough. Consider a fresh review when the response materially changed the work or a serious risk remains open, if another independent assessment could affect acceptance. Otherwise the review is finished when the remaining comments would not change whether to accept the work.
