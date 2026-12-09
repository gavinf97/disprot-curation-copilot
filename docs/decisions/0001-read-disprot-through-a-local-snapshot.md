# 1. Read DisProt only through a local snapshot

**Date:** 2026-12-09. **Status:** accepted.

**Context.** Live DisProt is a MongoDB database on a lab server shared with other projects. This
project must never change it, and the server's own permissions should not be the only thing
standing in the way of a mistake.

**Decision.** No database driver anywhere in the code. A maintainer refreshes a local SQLite
snapshot with `mongoexport` (read-only by design) over a fixed list of collections and fields;
everything else reads that snapshot read-only. Anyone else builds the same snapshot from the
public API.

**Consequences.** Curators need no lab network access. The snapshot can be up to one refresh
old, which is fine for drafting and review. Benchmarks use the public snapshot only.
