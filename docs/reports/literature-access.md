# Literature access: can the curation agent read the papers behind DisProt?

*Written for the DisProt curation team and this project. Data: public DisProt release
(snapshot downloaded 9 December 2026) and Europe PMC, queried the same day. Reproduce with
`python -m disprot_curation.reports.licensing`; full numbers in
[literature-access.json](literature-access.json).*

## Summary

- DisProt's current public release cites **4,313 papers** (by PMID) in its non-obsolete regions.
- **24% are open access with full text in Europe PMC.** The agent can fetch and read these
  directly, and any model provider may process them. They support 26% of DisProt's annotations.
- **44% are free to read but carry no open licence** (32% in Europe PMC or PubMed Central, 12% at
  the publisher). A person can read them; Europe PMC does not serve their full text to programs.
- **33% are subscription only.**
- Recent papers, which is where new curation happens, are far more open: **62% of papers from
  2020 on are open access** and another 24% are free to read.

So the agent can work unaided on about a quarter of DisProt's past literature and on most new
papers. For the rest, the curator supplies the PDF, one paper at a time.

## Access tiers

| Tier | Papers | Share | DisProt regions supported |
|---|---:|---:|---:|
| Open access, full text in Europe PMC | 1,018 | 23.6% | 3,663 (25.8%) |
| Free to read in Europe PMC or PMC, no open licence | 1,363 | 31.6% | 4,380 (30.8%) |
| Free to read at the publisher or elsewhere | 522 | 12.1% | 1,879 (13.2%) |
| Subscription only | 1,406 | 32.6% | 4,277 (30.1%) |
| Not found in Europe PMC (preprints) | 4 | 0.1% | 12 (0.1%) |

"Open access" means Europe PMC's open-access subset: the full-text XML may be downloaded and
mined. Its licences: CC BY 697 papers, CC BY-NC 108, CC BY-NC-ND 65, CC BY-NC-SA 17, CC0 1, not
stated 130.

## By publication year

| Years | Papers | Open access | Free in PMC | Free elsewhere | Subscription |
|---|---:|---:|---:|---:|---:|
| before 2000 | 384 | 0.5% | 17.7% | 20.8% | 60.9% |
| 2000-2009 | 1,422 | 3.6% | 29.7% | 19.3% | 47.4% |
| 2010-2014 | 974 | 24.9% | 47.0% | 6.8% | 21.3% |
| 2015-2019 | 1,015 | 40.0% | 32.5% | 6.3% | 21.2% |
| 2020 on | 514 | 61.5% | 16.3% | 7.4% | 14.8% |

## By publisher (from the DOI)

| Publisher | Papers | Open access | Free in PMC | Free elsewhere | Subscription |
|---|---:|---:|---:|---:|---:|
| Elsevier | 1,160 | 8.9% | 25.9% | 15.6% | 49.6% |
| Springer Nature | 784 | 45.5% | 17.2% | 5.2% | 32.0% |
| Elsevier (ASBMB journals, mostly JBC) | 473 | 7.2% | 44.2% | 35.1% | 13.5% |
| American Chemical Society | 366 | 8.2% | 20.5% | 2.2% | 69.1% |
| PNAS | 265 | 7.2% | 90.2% | 0.4% | 2.3% |
| Wiley | 238 | 10.9% | 34.5% | 21.8% | 32.8% |
| Oxford University Press | 163 | 57.7% | 30.1% | 7.4% | 4.9% |
| Science (AAAS) | 131 | 16.8% | 29.0% | 9.2% | 45.0% |
| PLOS | 131 | 100% | 0% | 0% | 0% |
| IUCr | 96 | 35.4% | 37.5% | 2.1% | 25.0% |

The journals cited most are J Biol Chem (506 papers), J Mol Biol (291), Biochemistry (272),
PNAS (265), Structure (202), Nature (160), Nature Communications (139) and Molecular Cell (130).
J Mol Biol (67% subscription only) and Biochemistry (74%) are the largest closed blocks.

## Routes for getting the text

| Route | Covers | Who may process the text | Status |
|---|---|---|---|
| A. Europe PMC open-access XML, fetched automatically | 24% of past papers; most new ones | Any model, including DeepSeek and GLM | Built (`papers/fetch.py`) |
| B. The curator adds the PDF: opens the paper through their own access and drops it in the inbox (`data/papers/inbox/<PMID>.pdf`) | everything the curator can read | Only the curator's own Claude session | Built; the review app lists the papers that need a PDF |
| C. Publisher text-mining APIs (Elsevier, Springer Nature, Wiley) with the university's subscription | about 900 of the subscription-only papers | Depends on each publisher's terms | Not built: needs the university library to confirm entitlement and API keys |

**On using a browser with academic credentials.** Having an AI browser open a paper through the
university's access while a curator is working on that paper is the same as the curator
downloading it, and is fine. Using it to download papers in bulk is not: publisher licences
forbid systematic or automated downloading, and publishers respond by blocking the whole
university's access. The project therefore supports one-paper-at-a-time PDF drops (route B) and
does not include a bulk downloader.

## Questions for the DisProt team

1. Text-mining licences (route C) often limit how much text may be reproduced from mined
   content. DisProt statements are verbatim sentences. Should statements from papers that are not
   openly licensed come only from route B, as they do today?
2. Should papers with non-commercial or no-derivatives licences be treated differently, given
   that DisProt's data are CC BY 4.0?
3. Can the university library confirm text-mining entitlements for Elsevier, Springer Nature and
   Wiley? Elsevier alone accounts for about 580 subscription-only DisProt papers.

## Method

For every PMID cited by a non-obsolete region of the public snapshot, Europe PMC's REST service
(`searchPOST`, `resultType=core`) gave `isOpenAccess`, `inEPMC`, `inPMC`, `license`, the DOI and
the full-text links with their availability codes. Tier rules: open access = `isOpenAccess` and
`inEPMC`; free in PMC = `inEPMC` or `inPMC` otherwise; free elsewhere = any full-text link marked
open access or free; else subscription. Publishers come from DOI prefixes. Each region cites one
paper; 14,211 non-obsolete regions cite a PMID.
