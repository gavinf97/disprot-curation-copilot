-- The local snapshot of DisProt. Two files share this schema:
--   data/snapshot/public.sqlite   built from the public release via disprot.org/api (anyone can build it)
--   data/snapshot/curator.sqlite  built from a read-only export of the live curator collection
-- Everything in the project reads these files; nothing reads DisProt's database directly.

CREATE TABLE meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE proteins (
  disprot_id      TEXT PRIMARY KEY,
  acc             TEXT NOT NULL,
  name            TEXT,
  organism        TEXT,
  ncbi_taxon_id   INTEGER,
  length          INTEGER,
  sequence        TEXT,
  uniref50        TEXT,
  uniref90        TEXT,
  uniref100       TEXT,
  released        TEXT,
  date            TEXT,
  obsolete        INTEGER NOT NULL DEFAULT 0,
  obsolete_reason TEXT,
  n_regions       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX proteins_acc ON proteins(acc);

-- region_id is not unique in the live curator collection (some ids appear twice), so each row
-- has its own key: <disprot_id>/<position of the region in the entry>.
CREATE TABLE regions (
  region_key       TEXT PRIMARY KEY,
  region_id        TEXT NOT NULL,
  disprot_id       TEXT NOT NULL,
  acc              TEXT NOT NULL,
  start            INTEGER NOT NULL,
  "end"            INTEGER NOT NULL,
  term_id          TEXT,
  term_name        TEXT,
  term_namespace   TEXT,
  term_ontology    TEXT,
  disprot_namespace TEXT,
  ec_id            TEXT,
  ec_name          TEXT,
  ec_ontology      TEXT,
  ec_go            TEXT,
  reference_source TEXT,
  reference_id     TEXT,
  curator_id       TEXT,
  validated        INTEGER NOT NULL DEFAULT 0,
  validated_at     TEXT,
  released         TEXT,
  unpublished      INTEGER,
  obsolete         INTEGER NOT NULL DEFAULT 0,
  date             TEXT,
  version          INTEGER,
  has_statement    INTEGER NOT NULL DEFAULT 0,
  statement_json   TEXT,
  cross_refs_json  TEXT,
  confidence_json  TEXT,
  raw_json         TEXT NOT NULL
);
CREATE INDEX regions_id  ON regions(region_id);
CREATE INDEX regions_acc ON regions(acc);
CREATE INDEX regions_ref ON regions(reference_source, reference_id);
CREATE INDEX regions_dp  ON regions(disprot_id);
CREATE INDEX regions_ec  ON regions(ec_id);

-- Terms a curator may pick: DisProt's controlled vocabulary (IDPO, ECO, MOD, MI, UO, ...) and
-- the GO terms DisProt already uses. Wider GO comes from the GO OBO file (ontology.py).
CREATE TABLE terms (
  term_id                TEXT PRIMARY KEY,
  term_name              TEXT NOT NULL,
  term_namespace         TEXT,
  term_ontology          TEXT NOT NULL,
  on_curation_interface  INTEGER,
  accessible_by_curators INTEGER,
  reference_required     INTEGER,
  go_evidence_code       TEXT,
  n_regions              INTEGER NOT NULL DEFAULT 0,
  source                 TEXT NOT NULL
);
CREATE INDEX terms_ontology ON terms(term_ontology, term_namespace);

-- Rows copied from curation_audit (curator snapshot only), for the review-mode benchmark.
CREATE TABLE audit_events (
  id         INTEGER PRIMARY KEY,
  action     TEXT,
  entity     TEXT,
  entity_id  TEXT,
  disprot_id TEXT,
  revision   INTEGER,
  at         TEXT,
  actor_role TEXT,
  changes_json TEXT
);
