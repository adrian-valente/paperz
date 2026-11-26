# paperz

A self-hosted research paper library for a small team. When you add a paper, paperz explores its
references, builds a typed citation graph, classifies and summarizes papers with an LLM, and keeps
live literature reviews per label. See `docs/design.md` for the design and
`planning/2026-11-26-sprint.md` for the current sprint.

## Quick start

Requirements: Docker via Colima (macOS) or any Docker engine, `uv`, `pnpm`, GNU make.

```bash
cp .env.example .env    # fill in the contact email and API keys
make dev                # full stack on http://localhost:8080
```

Development loop:

```bash
make install            # dependencies from lockfiles
make dev-api            # API with autoreload on :8000 (starts Postgres)
make dev-web            # Vite on :5173, proxies /api to :8000
make lint test          # what CI runs
```

`AGENTS.md` describes the repository layout, conventions and rules for parallel work.

Paper data comes from Semantic Scholar, Crossref, arXiv, bioRxiv/medRxiv, PubMed and Unpaywall.
Thank you to arXiv for use of its open access interoperability.
