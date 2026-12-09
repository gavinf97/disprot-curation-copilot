# 2. The agent drafts without seeing DisProt's annotations

**Date:** 2026-12-09. **Status:** accepted.

**Context.** If the agent could look up existing DisProt regions for a paper, its benchmark
scores would measure copying, and in review-existing mode it would anchor on the human answer.

**Decision.** The skill's scripts give the agent UniProt, SIFTS, the controlled vocabulary and
whether a protein has a DisProt entry, but never DisProt's regions. Comparison with DisProt
(novelty, duplicates, conflicts, suggestions) happens afterwards in code. During benchmark runs
the agent's web access is off.

**Consequences.** Drafts may duplicate existing regions; the post-processing labels them, and
the review app shows existing regions beside each draft.
