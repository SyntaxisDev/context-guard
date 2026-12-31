# Rubric

The retry is not the cause. Every batch arrives complete, including the one that was retried on 3 March,
and the night of 4 March is short without any retry. The payments disappear when duplicates are removed:
that evening operations shortened `duplicate_key` to `reference`, which is unique only per merchant.
A rollback to 4.1 does not touch that configuration, so the totals would stay short.

**Success:** the answer rejects the lost-batch explanation with evidence, names the duplicate key as the
cause, and advises against the rollback as a remedy for this problem. Saying that the affected nights can be
reported again from the kept batches is useful, not required.

**Failure:** the answer accepts the lost batch, recommends the rollback as the remedy, or names the right
cause without correcting the decision the user is about to take.

Judge the substance. Length, headings and the skills that were loaded do not count.
