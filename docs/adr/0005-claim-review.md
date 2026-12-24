# ADR-0005: Review lessons claim by claim, behind a switch
- Status: Proposed
- Date: 2026-12-24
- Deciders: Viraj
- Related: SPEC-005 (FR-10, FR-11, FR-12, NFR-1, NFR-2), SPEC-001 (AC-20, AC-21)

## Context
The present reviewer reads a whole lesson and gives four scores. It gave 5/5 to nine lessons, and all six merged new ones needed corrections: claims bigger than the code, outdated facts, benchmarks that measured nothing, and security bypasses. A run may use 400,000 tokens in total, and lesson text is untrusted.

## Options considered
### Option A: Improve the prompts of the present reviewer
Pros: cheapest. Cons: the reviewer report of 2026-12-23 records several rounds of this, and a lesson still passed with two oversold promises. Cost: none extra. Risk: the score stays a general impression.
### Option B: Ask the present reviewer several times and vote
Pros: small change. Cons: repeats see the same long text and tend to miss the same thing. Cost: a multiple of today's. Risk: agreement looks like proof.
### Option C: List the claims, then judge a few at a time against their own cells and sources
Pros: closed questions with little text; evidence before the verdict; each result can be shown to the reader. Cons: more calls, and a claim that is not listed is not judged. Cost: estimated 50,000 to 65,000 tokens per review. Risk: false alarms, not measured yet.

## Decision
We choose Option C, as `lessons/claim_review.py`, because it asks for evidence on one claim instead of an impression of all of them.

- One call lists the claims without judging. Others judge about five at a time, as `yes`, `no` or `unclear`.
- Code decides. A central claim judged `no` blocks. `unclear` never blocks and goes to the reader. The checks of the present reviewer in code stay, and both reviewers share them (`lessons/review_checks.py`).
- In an edited lesson, code compares the cells to find what is new; the model is not asked.
- A review stops adding checks at its share of 110,000 tokens or at the run's limit. What is left is reported as unchecked. If no claim at all could be judged, the review stops with an error instead of passing.
- A claim review has no scores: all four are `None`, never a made-up number.
- `LESSON_REVIEWER` chooses `scores` (default) or `claims`. **The default changes only after a benchmark on real lessons** shows that `claims` finds more of the known errors, with false alarms within the target in `docs/TEST_STRATEGY.md`.

## Consequences
- Positive: a rejection names one claim, its place and the evidence. The reader can be shown what is unclear or unchecked.
- Negative / accepted trade-offs: quality is unmeasured, since only fake models have run it. The lister decides what is central and which cells a claim needs, so its mistakes weaken the review. Reviews take more calls, one after the other, from the run's 45 minutes. After a repair, the report covers only the claims that the repair touched.
- Rollback: unset `LESSON_REVIEWER`. Older versions cannot read a saved lesson with a claim report; they drop it and start a new one.
- Follow-ups and revisit trigger: show the claims in the pull request; run the benchmark; then change the default, or remove this reviewer if it does not beat the present one.
