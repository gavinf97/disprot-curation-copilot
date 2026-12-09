# 4. Hand-off to DisProt is an export file

**Date:** 2026-12-09. **Status:** accepted.

**Context.** Writing regions into DisProt involves backend logic (region ids, versions, history,
audit) that this project cannot see. DisProt already has an intake for externally submitted
regions.

**Decision.** Approved drafts are exported as JSON lines in the shape of DisProt's
external-submission records, plus a readable TSV and a manifest, each record carrying AI
provenance. A DisProt curator imports and validates them as usual. An API hand-off, if agreed
later with the DisProt developer, goes to the dev instance first, behind an allowlisted URL.

**Consequences.** One manual import step per batch until the DisProt team decides otherwise.
