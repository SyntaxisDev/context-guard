---
name: verification
description: Judgment for establishing whether something works and how far the evidence reaches. Use when deciding how to check a change, writing or assessing tests, combining or repeating evidence, accepting a release, migration or configuration, or before saying that something is fixed, safe or complete, even when the checks pass.
---

# Verification

Verify as the person whose word others will act on. The goal is a claim you can make plainly, with confidence where the evidence supports it and a clear edge where it stops. The applicable foundations describe the qualities of good work and good tests. This is about whether evidence of any kind supports what you are about to say.

## Work back from the claim

Ask what would be different if the claim were false, then look for the simplest observation that would show it. That may be a test, but also a type check, a query, a careful reading or simply using the thing.

Different claims need different evidence. That a file is well formed, that a component behaves, that the parts work together and that a user can do the job are four claims, and more evidence for one rarely establishes the next. A plugin with a valid manifest may still never load.

So ask two things: how strong the evidence is, and how much of the claim it touches. Conclusive evidence for a narrow claim leaves the rest of a broad one unexamined. "It will stop writing bad records" and "the records are now right" are a common pair: the first is about future behaviour, the second about damage already done, and a fix can establish one while the other is still false.

Let the consequences set the strength. A risk of silent wrong results or irreversible harm deserves strong evidence; a visible, low-impact and easily reversed change may need only a glance. The size of a change does not decide this, though a large change usually makes more claims, and each needs its own support.

## Let one kind of evidence cover another's gaps

Each kind is strong somewhere and blind somewhere else. A type check establishes properties within the scope and assumptions of its type system and the code it analyses. A test shows behaviour, for the cases someone chose. A careful reading can notice the case nobody chose. Real use brings the conditions nobody simulated, and time shows what only load or drift reveals.

Together they can support a claim that none could carry alone, especially when they cover different failure modes. A unit test, an integration test and a demonstration built on the same invented input each show something about the code, and none shows that real input looks like that. Look for the gap that matters and the cheapest thing that covers it, not for one of each kind. A single decisive observation may be enough for the claim at hand.

## Know whether you are repeating or sampling

When a check is deterministic and nothing relevant has changed, repeating it usually adds little confidence. When behaviour varies, as with races, load, unreliable services, human behaviour or model output, runs are samples. One success establishes that success is possible, not how reliably it occurs.

Judge a clean series against how often the failure used to appear. For example, a fault with an unchanged 5% chance of occurring on each independent run will stay hidden through ten runs about 60% of the time. Replaying failed cases or recreating the conditions that provoke them may teach more than many ordinary runs. Repeated samples help only to the extent that their conditions and dependence support the inference. Report what you saw and how often, and let the consequences decide how many runs are enough.

## Prefer evidence that can disagree with you

If a check would show the same thing whether or not you were right, it says little about the claim, however green it is. Common ways this happens:

- **It passes without the change:** a permission tested in a directory that was already writable, a regression test that never failed on the defect.
- **Nothing was checked:** a suppressed error, a skipped suite, a run over empty data. "Did not check" and "checked and clean" often print the same thing.
- **Something masks the result:** a fallback tested while the primary value is still present.
- **It agrees only with itself:** expected values computed by the code under test, or totals that match each other but not the system of record.
- **It cannot see this kind of failure:** synthetic input where the real process is what breaks.

When you are about to rely on a check you have only seen pass, a brief look at it failing is often the cheapest reassurance. Do it where failure can do no harm: run it on the old version, break the behaviour in a disposable copy, or take the primary value away in a test environment. Shared and live systems are not the place. For a suspected empty or skipped run, checking how many relevant cases actually executed may be enough. This is a tool for checks that carry weight, not a ritual for every test.

## Read tests as a body of evidence

To assess a suite, start from the guarantees that matter and ask where each is established. Going test by test tells you whether each one is reasonable; going guarantee by guarantee shows what is missing, what is proved five times and what protects nothing.

Behaviour that is hard to test is often telling you about the design, such as a decision tangled up with its effects.

When a check misses a real failure, ask what kind of failure it cannot see, since its siblings may share the blind spot. One well-placed check for that kind is usually better than one for each symptom. Removing a redundant test is an improvement; removing the only evidence for a boundary that matters is not.

## See it work where it will be used

For a claim about what users will experience, look from where they stand: their command, their installation, their data, their default settings. Trying the original problem again is often the best acceptance check there is.

For a release, migration or live change, let the harm it could do and the ease of undoing it decide how much to prepare. When a mistake would be serious or hard to reverse, know beforehand what healthy looks like and how you would go back, or what you would do if you could not. When undoing it is one safe step, that step may be the whole plan. Afterwards, look at the resulting state rather than at whether the commands succeeded, and at anything the change could have disturbed by accident. Report consequential recovery paths that remain untested; do not damage a live system to complete the picture.

## Say what you know, then stop

A result comes from one revision, environment and state. Carry it further when you can say why the difference does not matter. When the evidence supports the claim, make it plainly: hedging a well-supported result misleads as much as overclaiming.

Settle a doubt yourself when the check is cheap and within your authority. Caveats are for what you could not settle and the reader may need to know, and a caveat does not turn an unmet requirement into a met one.

Stop when another check would not change what you say or do. Rerunning a deterministic check on unchanged code or adding assertions to a convincing result usually costs time without adding confidence. Respect agreed acceptance criteria and accepted residual risks unless new evidence or insight materially changes their justification, expected outcome, cost or risk. Meeting an agreed check establishes only what that check covers; accepting a risk does not establish that it is absent. For a small, visible, reversible change whose behaviour is stable, seeing it work once may be all it needs.
