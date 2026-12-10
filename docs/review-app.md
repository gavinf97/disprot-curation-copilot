# The review app

A web page on your own computer for checking AI-drafted DisProt annotations: the paper on one side,
the drafts on the other. You accept, edit or reject each draft. Nothing is sent to DisProt: approved
annotations leave only as an export file that you hand to the DisProt team.

## Start

```
disprot-curation review          # or: python -m disprot_curation.review.app
```

Open <http://127.0.0.1:8765>. The app reads the DisProt snapshot in `data/snapshot/` (the curator
snapshot if there is one, otherwise the public one) to show existing regions and to offer terms.

There is no login. The app listens on 127.0.0.1 only, so other computers cannot reach it; keep it
that way. The first time, open **Settings** and enter your name (needed), ORCID and DisProt curator
id. They stay in `data/review/curator.json` and sign every decision you make.

With Docker instead: `docker compose up --build`, then the same address. The comments at the top of
`docker-compose.yml` explain the options (another port, your user id).

## Try it without running a model

```
disprot-curation review-demo     # or: python -m disprot_curation.review.demo
```

This makes a demo run, `data/runs/demo/`, from two or three papers of the **public** DisProt
release: their regions become drafts, and one has its boundaries moved on purpose so you can see a
conflict, a warning and a blocking check. The demo "paper text" is not the paper: it is the
statements DisProt curators quoted from it, and it says so at the top. It also makes a few demo
suggestions. Decisions you make on the demo stay in the review log like any other.

## Pages

**Queue.** Papers from the triage queue and every paper with drafts. Open a paper from here.

**Triage.** The model's label for each new paper. Accept it, or override it with your own label
and an optional note. Undo puts it back.

**Paper.** The paper on the left: the PDF (you can select its text) or the saved text with section
and page headings. One card per draft on the right:

- the protein (links to UniProt and DisProt) and a track: DisProt's existing regions on this protein
  in grey, this draft in colour, and hatched the residues a cited PDB structure has no coordinates
  for (only when that structure's SIFTS file is already on this computer; the app never downloads);
- the novelty badge: new protein, new region, new term or evidence on a known region, duplicate of
  a DisProt region, or conflict with one;
- the term and the evidence (ECO), and the statements. **Click a statement** to find and highlight
  it in the paper. Line breaks, ligatures (ﬁ), curly quotes and hyphens at line ends are ignored
  when matching. "not found in saved text" means the quote is not in the saved text word for word;
- **red** blocking checks and **amber** warnings. Warnings are for reading. A blocking check must be
  resolved before the draft can be accepted: fix it with an edit (tick "This edit fixes" in the edit
  form), or override it with a note in the card saying why it is fine.

Then decide:

- **Accept** works only after you have opened at least one statement in the paper.
- **Edit** is "accept with my changes": start, end, term, evidence, statements and cross references.
  Statements must be copied word for word from the paper, or marked *Curator statement* when they are
  your own words. The draft as the model wrote it and your version are both kept.
- **Reject** needs a reason.
- **Reopen** a decided draft to change your decision.

**Suggestions.** From the review-existing mode: suggested changes to regions already in DisProt. The
app changes nothing in DisProt. If you agree, make the change in DisProt's own curation interface,
then mark the suggestion **Applied in DisProt**. Otherwise **Dismiss** it with a note. A suggestion
whose region has changed in DisProt since it was made is flagged.

## Export

The **Export** button (or `disprot-curation export [--run RUN] [--out DIR]`) writes a new folder,
`data/exports/<date and time, UTC>/`, with:

- `external_submissions.jsonl`: one record per accepted or edited region, in the shape of DisProt's
  external submissions, plus `ai_provenance` (model, run, reviewer, what you edited, which checks you
  overrode and why). Each record is checked against `handoff/external_submission.schema.json`;
- `annotations.tsv`: the same regions, one readable row each;
- `manifest.json`: counts, the drafts that were refused and why, and a checksum of each file.

A draft is refused while it has an unresolved blocking check, or when its draft file changed after
you reviewed it (reopen it and review it again). Every export holds all accepted and edited drafts;
a region keeps the same `ext_submit_id` from one export to the next. Nothing is sent: give the
folder to the DisProt team.

## What is kept

Every action (opening a statement, accepting, editing, rejecting, reopening, triage and suggestion
decisions) is added to `data/review/review.sqlite` with who and when. Nothing in it is ever changed
or deleted; what a page shows is worked out from it, so every decision can be traced. `data/` stays
on this computer and is never committed.
