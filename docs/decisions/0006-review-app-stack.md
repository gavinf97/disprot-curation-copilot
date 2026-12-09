# 6. Review app: FastAPI, plain JavaScript and PDF.js, on localhost

**Date:** 2026-12-09. **Status:** accepted.

**Context.** Curators asked for something clean and simple that shows the paper beside the
annotations and highlights the supporting quote.

**Decision.** A small FastAPI server with plain HTML, CSS and JavaScript, and a vendored PDF.js,
bound to 127.0.0.1, one curator per instance, packaged as a read-only container. Streamlit was
rejected because it re-runs the page on every click, which loses the PDF position.

**Consequences.** No login in version 1; curator identity comes from a local settings file.
