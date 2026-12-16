# Contributing to paperz

paperz is a self-hosted research-paper library: a FastAPI + Postgres backend (`backend/`,
Python 3.12), a React 19 + TypeScript frontend (`frontend/`, Vite, TanStack Router/Query,
Tailwind v4 + shadcn/ui), a Playwright E2E suite (`e2e/`), all wired together by one Docker
Compose stack. `README.md` is the overview; `docs/architecture.md` is the reference for the
code as built; `docs/design.md` is the original design, marked where the implementation
superseded it.

## Requirements and setup

- A Docker engine — on macOS, [Colima](https://github.com/abiosoft/colima) started as
  `colima start --vm-type vz --vz-rosetta --cpu 4 --memory 8` (not Docker Desktop; all images
  ship `linux/arm64` builds).
- `uv` (backend, resolves against public PyPI), `pnpm` + Node 24 (frontend), GNU make.

```bash
make install        # backend (uv sync --locked) and frontend (pnpm install --frozen-lockfile) deps
cp .env.example .env   # only needed to run the stack; fill in your keys (see README)
```

Never run `uv` or `pip` directly — always through the `make` targets, so the lockfiles stay
portable (the Makefile forces `UV_DEFAULT_INDEX=https://pypi.org/simple`).

## Repository layout

```text
backend/                Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, uv
  paperz/
    api/                routers, one module per area, registered in api/__init__.py
    contracts/          shared interfaces (domain types, protocols) and their in-memory fakes
                        (contracts/fakes.py)
    core/               settings, database session, blob store, the shared HTTP layer, rate limits
    models/             SQLAlchemy models
    schemas/            Pydantic API schemas: the API contract
    sources/            metadata clients: S2, Crossref, arXiv, bioRxiv, PubMed, Unpaywall, DataCite
    pipeline/           identifiers, dedup/upsert, PDF fetch; pipeline/steps/ = the queue steps
    queue/              the paper queue and its dispatcher, the reference-search job
    parsing/            GROBID client and TEI parser: sections, references, figure/table captions
    llm/                LiteLLM client, cache, usage, prompt rendering; llm/defaults/ = the
                        shipped taxonomies and prompt templates
    labels/, reviews/   the label vocabulary; on-demand review pages
    search/             hybrid full-text + pgvector search
    graph/              local graph queries
    annotations/        shared PDF annotations (notes/ = private per-paper notes)
    references/         reference pairing, identifiers in raw references, web references,
                        citation-key matching
    library/            the library list: filters, sort, cursor paging, counts
    chat/               tools/ = the tool registry and the library tools (one definition for chat
                        and MCP); harness/ = turn runner, loop, budgets, context, citation check;
                        store.py, queries.py = persistence and API reads
    mcp/                the MCP server at /api/v1/mcp: the registry's read-only tools, Bearer
                        tokens
    admin/              taxonomy, prompts, models, staleness, bulk reprocess, usage
    devtools/           E2E mocks (sources, GROBID, LLM), fixture recorders, backfills, llm_eval
    worker.py, main.py  entry points: python -m paperz.worker, uvicorn paperz.main:app
    openapi.py          python -m paperz.openapi writes the OpenAPI schema
  alembic/versions/     migrations
  openapi.json          the committed API contract (generated)
  tests/                pytest; fixtures/<source>/ = recorded HTTP responses, fixtures/grobid/ =
                        recorded GROBID TEI
frontend/               React 19 + TypeScript, Vite, TanStack Router/Query, Tailwind v4 + shadcn/ui
  src/router.tsx        the route table
  src/routes/<area>/    pages: library, papers, reader, graph, labels, search, needs-pdf,
                        queue (Activity), settings, admin, auth, chat
  src/api/              the generated schema.d.ts and the openapi-fetch client (client.ts)
  src/components/       ui/ = shadcn components, primitives/ = the app's own building blocks,
                        chat/ = the side panel's and Chat page's components, one folder per
                        other area
  src/lib/              query keys, SSE events, theme, the pdf.js entry point, the chat stream
  scripts/shots/        screenshot harness (see its README)
e2e/                    Playwright specs (sprint1-7), run by make e2e
docs/                   architecture.md, design.md, design/2026-12-07-reading-room/ (the interface
                        design), screenshots/
scripts/check_leaks.sh  the leak check (make leaks)
```

## Make targets

| Command | What it does |
|---|---|
| `make install` | install backend and frontend dependencies from the lockfiles |
| `make dev` | run the full stack in Docker (http://localhost:8080) |
| `make dev-db` | start only Postgres for local development |
| `make dev-api` | run the API locally with autoreload (http://localhost:8000) |
| `make dev-web` | run the Vite dev server (http://localhost:5173, proxies /api to :8000) |
| `make migrate` | apply migrations to the dev database |
| `make lint` | ruff, ruff format --check, mypy (strict), eslint, tsc |
| `make fmt` | auto-format the backend |
| `make test` | backend tests (starts this checkout's throwaway Postgres), then vitest |
| `make test-db-up` / `make test-db-down` | start / remove that throwaway test database |
| `make openapi` | regenerate `backend/openapi.json` and `frontend/src/api/schema.d.ts` |
| `make openapi-check` | fail if the committed API contract is out of date |
| `make e2e` | build the isolated E2E stack (`docker-compose.e2e.yml`, web on 127.0.0.1:18080, mock sources) and run the Playwright suite in `e2e/` |
| `make e2e-down` | stop and remove the E2E stack (volumes included) |
| `make leaks` | leak check of the tracked files (`scripts/check_leaks.sh`) |
| `make llm-eval` | opt-in, costs real money: run the real prompts on live-library papers (needs the dev stack + a Mistral key); `make llm-eval CHAT=1 YES=1` runs the chat eval instead. The reports contain your library's text: never commit them |

## Tests

- `make test` runs the backend pytest suite and then the frontend vitest suite. The backend
  tests start a throwaway Postgres per checkout (`docker-compose.test.yml`, compose project
  `paperz-test-<checkout-dir>` on a random host port) unless `PAPERZ_DATABASE_URL` is already
  set (CI does that). `make test-db-down` removes it again.
- Database tests are marked `@pytest.mark.db` and use the `db_session` fixture — a transaction
  that is rolled back after each test.
- Tests never touch the live network: external HTTP is mocked with `respx` against recorded
  fixtures under `backend/tests/fixtures/<source>/` (and recorded GROBID TEI under
  `backend/tests/fixtures/grobid/`). GROBID is never live in tests — use the recorded TEI or
  `paperz.contracts.fakes.FakeGrobidClient`. The LLM is never live either — use
  `paperz.contracts.fakes.FakeLlmClient` or `respx` against handwritten provider-shaped
  responses.
- **Public/private fixtures rule:** everything under `backend/tests/fixtures/` must be
  redistributable — never add an API response, full text or user data there without a licence
  that allows redistribution; full texts only under CC BY or CC0, credited in `NOTICE`.
  `backend/tests/fixtures_private/` exists only in the maintainer's repository (the public
  export leaves it out); tests that use it are marked `@pytest.mark.private_fixtures` and skip
  when the directory is absent, and every behaviour they check must also be checked on a public
  fixture.
- **Chat and MCP:** test the harness with `FakeLlmClient.script_chat` (scripted streaming steps,
  tool calls, usage through `on_usage`), `FakeToolRegistry` and `InMemoryChatStore` from
  `paperz.contracts.fakes`; the streaming client with `respx` against synthetic Mistral-shaped
  chunks; E2E with the mock LLM's scenarios, picked by a marker in the question (`[e2e:read]`,
  `[e2e:general]`, `[e2e:note]`, `[e2e:slow]`; `paperz/devtools/mock_llm.py`).
  `backend/tests/test_chat_wiring.py` runs a whole turn with the real registry, harness and
  store. A store and its in-memory fake go through the same parametrized tests. The shared
  vocabulary is in `paperz.contracts.chat`.
- **A test must be able to fail.** Check every test that guards a fix or a rule by reverting the
  fix and watching it fail. Races, idempotency, locks and stream buffers get tests that force
  the interleaving (barriers, a store that pauses, slow readers), not sequential calls. Test
  through the entry point that actually runs (the route, the devtool's `main`), not only an
  inner function. Run a new E2E spec twice in a row on the same stack.
- Frontend tests run in vitest/jsdom, which has no canvas: mock `react-pdf` (or `@/lib/pdfjs`)
  in component tests — `frontend/src/components/reader/pdfjs-fake.tsx` is the ready-made fake —
  and import pdf.js only through `src/lib/pdfjs.ts`. Real PDF rendering is covered by the
  Playwright suite.
- E2E: `make e2e` builds the isolated stack (own compose project `paperz-e2e`, web on
  127.0.0.1:18080, mock sources/GROBID/LLM in synthetic mode, two worker replicas) and runs the
  specs in `e2e/specs/` against it; `make e2e-down` tears it down. Run it for anything that
  touches the pipeline, queue, reader or chat.

## The API contract

The API contract is generated, never hand-written: `make openapi` runs
`python -m paperz.openapi` to write `backend/openapi.json` and then regenerates
`frontend/src/api/schema.d.ts` (the typed `openapi-fetch` client in `frontend/src/api/client.ts`
consumes it — never hand-write API types). Commit both generated files with your change; CI's
`api-contract` job runs `make openapi-check` and fails on drift. Add routers in their own module
under `backend/paperz/api/` and register them in `api/__init__.py`; schemas live in
`backend/paperz/schemas/`.

## Migrations

Add a new file in `backend/alembic/versions/` named `<rev>_<short-id>_<slug>.py` (e.g.
`0027_F1_paper_figures.py`), with `down_revision` set to the current head. Never edit an
already-merged migration — write a new one instead.

Alembic refuses to run without an explicit `PAPERZ_DATABASE_URL`: it never falls back to the
settings default (`127.0.0.1:5432`, where `make dev`'s database listens). Use `make migrate` for
the dev database and `make test` for your checkout's test database; anything else must name its
database in the variable.

## Secrets

API keys come only from the environment / `.env` (git-ignored; `.env.example` lists the keys).
Never put a key in code, fixtures, logs, error messages, cache keys, or the frontend. Fake
secrets in tests contain `not-a-real` (e.g. `sk-test-not-a-real-key`), and people in fixtures and
examples use `example.org` addresses.

## Leak checks

Three layers, sharing one vocabulary (the `PAPERZ_*` secret names, the `pz_` API token format,
the `not-a-real` convention for fake values):

- `make leaks` (= `scripts/check_leaks.sh`), locally, in pre-commit and in CI. It fails on: a
  tracked `.env` (other than `.env.example`); a non-placeholder value in `.env.example` (values
  must be empty or `<placeholder>`); a `PAPERZ_*KEY/SECRET/PASSWORD/TOKEN` set to a literal;
  private-key blocks; `sk-`, GitHub, Slack, AWS, Google, JWT and `pz_` token patterns; long
  literal API-key values; URLs with a password other than the development default; email
  addresses outside the reserved example domains (`example.com/.org/.net`, `*.example`,
  `*.test`, `*.invalid`, `*.localhost`). It prints only the first 4 characters of a secret.
  `--untracked` also scans files you have not added yet.
- gitleaks with `.gitleaks.toml` (default rules plus paperz's secret names and token format) —
  in pre-commit on staged changes and in CI over the full history. Without installing it, from
  a full clone (in a git worktree `.git` is only a pointer, so scan the main checkout):

  ```bash
  docker run --rm -v "$PWD:/repo:ro" zricethezav/gitleaks:v8.30.1 git /repo --redact
  ```

  Do not `gitleaks dir` a working directory that holds a real `.env`, `node_modules/` or
  `.venv/` (it reads ignored files too); scan the tracked files instead:
  `git ls-files -z | tar --null -T - -cf - | docker run --rm -i --entrypoint sh zricethezav/gitleaks:v8.30.1 -c 'mkdir /s && tar -xf - -C /s && gitleaks dir /s --redact'`.
- `.pre-commit-config.yaml` on every commit: gitleaks, `detect-private-key`,
  `check-added-large-files`, `check-merge-conflict`, `forbid-new-submodules` and
  `check_leaks.sh`. Set it up once per clone:

  ```bash
  pipx install pre-commit     # or run it without installing: uvx pre-commit <command>
  pre-commit install          # hooks now run on every git commit
  pre-commit run --all-files  # run everything once
  ```

When a check fires:

- **A real secret:** remove it and rotate it at the provider; if it was ever committed, treat it
  as leaked even after a history rewrite. Never allowlist a real secret.
- **A fake value in a test:** make it contain `not-a-real`, or keep it short.
- **A person in a fixture or an example:** use an `example.org` address.
- **A genuine false positive:** for `check_leaks.sh`, add an anchored line to `.leaks-allowlist`
  in the form `CHECK:FILE:MATCH` (a POSIX ERE scoped to one file and the exact value, with a
  comment saying why it is safe); for gitleaks, add an allowlist entry in `.gitleaks.toml` with a
  `description`, scoped by rule, path or regex.

## Pull request checklist

1. `make lint` and `make test` pass.
2. If you changed an API route or schema: `make openapi`, and commit both
   `backend/openapi.json` and `frontend/src/api/schema.d.ts`.
3. `make leaks` passes (run it before pushing; CI runs it too).
4. For changes to the pipeline, queue, reader, chat or any screen: `make e2e` passes.
