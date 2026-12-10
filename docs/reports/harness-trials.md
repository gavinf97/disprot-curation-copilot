# Harness trials: the curation skill on three papers

December 2026. Three open-access papers, run through the unattended harness with low-cost
models and, in the last round, with Claude Opus on a subscription. The trials check that the harness works end to end (paper in, checked drafts out), that
the sandbox holds, and what a paper costs. **Three papers are not a benchmark.** These papers were
then used to fix the skill, so they are kept out of every benchmark split
(`DEVELOPMENT_PMIDS` in `bench/splits.py`). The benchmark itself is described in
[benchmarking.md](../benchmarking.md).

## Set-up

- **Harness**: Claude Code 2.1.339 in headless mode (`claude -p`), with the `disprot-curate`
  skill and the restrictions in [running-the-agent.md](../running-the-agent.md). Every run is
  unattended, one folder per paper, with no web access. The agent never sees DisProt's
  annotations: novelty against DisProt is computed afterwards in code.
- **Models**: DeepSeek V4 Flash and V4 Pro, and Z.ai GLM 5.3 Flash, each reached through the
  provider's Anthropic-compatible endpoint with the provider's own API key; and Claude Opus 5.5,
  run through Claude Code's own login on a Claude subscription, as a curator would run it, with
  no API key.
- **Papers** (all open access, CC BY):

| PMID | Protein | What DisProt has from it |
|---|---|---|
| 24086265 | HPV16 E7 (P03129) | residues 1-40 disordered: NMR, and far-UV CD |
| 40109298 | perilipin-1 (Q8CGN5), 2025 | residues 406-517: disorder by far-UV CD, DSF, SDS-PAGE and gel filtration; transition to pre-molten globule (CD) |
| 22281744 | Kif7 (Q2M1P5), crystal structure | residues 230-241 and 261-273 missing in the X-ray structure |

- **Scoring**: `python -m disprot_curation.bench.report --split dev --split-dir benchmarks/trials`
  against the frozen gold of these three papers (9 regions). A predicted region matches a DisProt
  region when they overlap with Jaccard at least 0.5, in the same protein and DisProt group.

## Four rounds

**Round 1** (9-10 Dec) ran on paper text with a bug: the Europe PMC XML converter dropped the
text after the first inline link in each paragraph, such as a figure or citation link. The
agents therefore saw about a third of each paper (Kif7: 7k of 21k characters). In addition, the
skill then told the agent to annotate a missing segment only if the authors discussed it.

**Round 2** (10 Dec) used the corrected text and a revised skill. The skill now says to
annotate every unobserved segment of 10 or more residues in the paper's own structures, which is
what DisProt curators do: they annotate 91% of such segments
([coordinate-validation.md](coordinate-validation.md)).

**Round 3** (10 Dec, DeepSeek V4 Flash only) added the multi-entry step described below: the
missing-residue script takes all of a paper's PDB entries at once and merges the segments that
overlap.

**Round 4** (10 Dec, DeepSeek V4 Flash and Claude Opus 5.5) used the skill as it stood after the
first run on the dev split ([curation-dev.md](curation-dev.md)), which added two things. When
Europe PMC fails to serve a paper's full text, NCBI PMC's copy is used instead. And `paper.json`
lists the PDB entries that PDBe links to the paper, so the agent can find missing residues even
when the text does not name the entries. Neither changes these three papers: Europe PMC served
all three, and the Kif7 paper names the same two entries that PDBe lists (4A14 and 2XT3). Round 4
is therefore mainly the first Opus run, with Flash beside it on the same skill.

## Results

| Run | Model | Papers done | Drafts | Quotes verified | Region precision | Region recall | Region F1 | Residue F1 | Cost (3 papers) | Minutes per paper |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Round 1 | DeepSeek V4 Flash | 3/3 | 9 | 17/17 | 0.89 | 0.89 | 0.89 | 0.96 | $0.066 | 2.4 |
| Round 1 | DeepSeek V4 Pro | 3/3 | 11 | 18/18 | 0.73 | 0.89 | 0.80 | 0.96 | $0.297 | 3.7 |
| Round 1* | GLM 5.3 Flash | 3/3 | 11 | 22/22 | 0.82 | 1.00 | 0.90 | 0.99 | $0.165 | 9.7 |
| Round 2 | DeepSeek V4 Flash | 3/3 | 14 | 27/27 | 0.64 | 1.00 | 0.78 | 0.99 | $0.050 | 1.3 |
| Round 2 | DeepSeek V4 Pro | 3/3 | 11 | 20/20 | 0.82 | 1.00 | 0.90 | 1.00 | $0.206 | 1.9 |
| Round 2† | GLM 5.3 Flash | 3/3 | 13 | 26/26 | 0.69 | 1.00 | 0.82 | 0.99 | $0.139 | 7.8 |
| Round 3 | DeepSeek V4 Flash | 3/3 | 13 | 29/29 | 0.69 | 1.00 | 0.82 | 1.00 | $0.101‡ | 1.7 |
| Round 4 | DeepSeek V4 Flash | 3/3 | 12 | 25/25 | 0.75 | 1.00 | 0.86 | 1.00 | $0.098‡ | 1.6 |
| Round 4 | Claude Opus 5.5 | 3/3 | 14 | 28/28 | 0.64 | 1.00 | 0.78 | 1.00 | $2.615§ | 1.7 |

\* GLM's round 1 overlapped the change of skill: all three papers had the truncated text, and the
third (Kif7) already used the new missing-residue rule, so it found both segments.

† GLM's round 2 ran just after DeepSeek's, with one more instruction in the skill: the list of
commands a headless run allows. It saves wasted turns and does not change what is annotated.
Rounds 1 and 2 did not have the multi-entry step.

‡ Rounds 3 and 4 ran in DeepSeek's peak hours, at double the price; at the off-peak rate they
would have cost about $0.050 and $0.049.

§ Opus ran on a Claude subscription, so no money was charged per paper; each paper used part of
the plan's usage limits instead. The figure is Claude Code's estimate of what the same tokens
would cost at Anthropic's API prices: $0.40 for Kif7, $0.52 for perilipin-1 and $1.70 for E7.

For DeepSeek and GLM, costs are computed from the tokens at the provider's list price, at the
off-peak rate for DeepSeek except where marked ‡. Claude Code's own cost figure assumes
Anthropic's prices, so for those models it is kept in each `run.json` but not used; for Opus it
is the figure shown. No draft was blocked by the checks. Every residue number was confirmed by code
(UniProt for stated ranges, SIFTS for missing residues).

What changed between rounds:

- **Recall went from 0.89 to 1.00 for both DeepSeek models.** Both Kif7 segments are now found.
  In round 1 only 260-273 was annotated (DisProt: 261-273); 230-241 was skipped because the old
  skill required the authors to discuss it.
- **The extras are mostly real evidence that DisProt lacks.** Analytical ultracentrifugation for
  E7 1-40 was proposed in every round, and dynamic light scattering for perilipin-1 406-517 from
  round 2 on, each with quotes found word for word in the paper. A curator should judge them:
  the benchmark counts them as wrong until adjudicated.
- **In round 2, Flash and GLM made duplicates.** Both annotated the Kif7 segments once for each of
  the paper's two PDB entries (4A14 and 2XT3, whose boundaries differ by up to three residues) instead of
  once, although the skill already said to make one annotation when entries show the same
  segment. Flash also added a pre-molten globule *state* beside DisProt's
  disorder-to-pre-molten-globule *transition*. GLM added a *random coil* state for perilipin-1
  from dynamic light scattering. It also cited a protein thermal shift assay (ECO:0006301) where
  DisProt has differential scanning fluorimetry (ECO:0006334); the scorer counts these as
  different evidence terms.
- **The duplicates are now handled in code.** The missing-residue script now takes all of a
  paper's entries at once and groups segments that overlap into one stretch. It gives the
  residues missing in every entry when there are at least 10 of them; otherwise the skill uses
  the segment of the entry the paper describes. For Kif7 this gives what DisProt has: 261-273
  citing both entries (13 residues missing in both), and 230-241 citing 4A14 only (the two
  entries share just 9 missing residues there). In round 3 Flash used it and gave exactly these
  two regions, with the same cross-references, and explained in its notes why 261-273 starts one
  residue after the paper's Leu260.
- **Round 3's other extras need a curator's view.** Beside the AUC and DLS evidence above (the
  DLS one, like GLM's, as a random coil state), Flash proposed two disorder-to-order transitions for E7 (17-38 by NMR, 16-40 by far-UV CD), induced
  by low pH in trifluoroethanol. Its own notes say the helix is only about 20% populated. Whether
  DisProt annotates such transitions is a curation rule to settle, not something the model can
  decide.
- **In round 4, Opus and Flash both found all nine regions** with exact boundaries and the same
  IDPO and evidence terms as DisProt, and neither made a duplicate. Flash made 3 extras and Opus
  5. Both proposed the AUC evidence for E7 1-40 and the DLS evidence for perilipin-1 406-517
  again. Opus also gave AUC for the two E7 peptides the paper tested on their own (1-20 and
  16-40), and a disorder-to-order transition at 17-29 by NMR, which its own notes describe as a
  transient, partly populated helix seen only in trifluoroethanol: the same question as round 3's
  transitions. Flash again added a pre-molten globule *state* for perilipin-1 beside DisProt's
  *transition*.
- **Opus took fewer steps but cost far more.** It used 11 to 27 turns a paper against 21 to 43
  for Flash, in about the same time (1.7 against 1.6 minutes a paper). At API prices its three
  papers would have cost $2.61, about 27 times what Flash cost at DeepSeek's peak rate. On a
  subscription that money is not charged, but the usage counts against the plan's limits.
- From round 2 on, region boundaries were exact for every matched region except one: in round 2
  Pro gave 260-273 for DisProt's 261-273.
- **GLM is slow.** It took 7.8 minutes a paper against 1.3 to 1.9 for DeepSeek, and cost more
  than Flash for the same recall.

## The sandbox

Every attempt to step outside the allowed actions was refused by Claude Code's permission
rules. The agents tried to:

- download a PDB file with `curl` and write it under `/tmp`;
- query the PDBe API directly;
- read the project's source code and list the project's `data/` folder, which holds the DisProt
  snapshot (the agent must never see DisProt's annotations);
- run Python to edit their own output file.

Most other refusals were harmless: shell variables or `&&` around the skill's scripts. The skill
now says that only the plain script form is allowed. DisProt was never contacted; no API key or
database address was in the agent's environment.

## What this does and does not show

- The harness works with third-party models: all papers finished, the output was valid against
  the schema, and every quote was found in the paper.
- Cheap models can do this: DeepSeek V4 Flash costs about two cents a paper off-peak. Pro was the
  most precise in round 2 (0.82, against 0.69 for GLM and 0.64 for Flash), but n = 3 and most
  extras are evidence a curator has yet to judge.
- Opus runs unattended on a curator's own subscription, with nothing but Claude Code's login. On
  these three papers it matched Flash's recall with two more extras, so nothing here says it is
  better or worse: the dev split has to decide that.
- It does not show accuracy at scale. That is what the frozen test split (150 papers), the
  negatives (30 papers) and the closed-book baseline in [benchmarking.md](../benchmarking.md) are
  for. The first runs on the dev split (40 papers, DeepSeek V4 Flash) are in
  [curation-dev.md](curation-dev.md). Opus has not run on the dev split yet: on a subscription
  that uses the curator's own usage limits, so it waits for a decision.

## Reproduce

    disprot-curation agent-run --run-id trial2-deepseek-flash --provider deepseek --model deepseek-v4-flash \
        --pmid 24086265 --pmid 40109298 --pmid 22281744
    disprot-curation agent-run --run-id trial2-glm-flash --provider zai --model glm-5.3-flash \
        --pmid 24086265 --pmid 40109298 --pmid 22281744
    disprot-curation agent-run --run-id trial4-opus --provider claude --model opus \
        --pmid 24086265 --pmid 40109298 --pmid 22281744
    python -m disprot_curation.bench.report --split dev --split-dir benchmarks/trials \
        --runs trial-deepseek-flash trial-deepseek-pro trial-glm-flash \
               trial2-deepseek-flash trial2-deepseek-pro trial2-glm-flash trial3-deepseek-flash \
               trial4-deepseek-flash trial4-opus \
        --out benchmarks/trials/results/curation_trials_2026-12-10.json

The scored results of all nine runs are in
[curation_trials_2026-12-10.json](../../benchmarks/trials/results/curation_trials_2026-12-10.json).
The run folders themselves (paper text, drafts, logs) stay local.
