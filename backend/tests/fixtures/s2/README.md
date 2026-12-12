# Semantic Scholar fixtures (synthetic)

Seven JSON envelopes in the `record_fixtures` format (see `tests/fixture_support.py`), one per
recorded request. **They are synthetic, not recorded API output**: the Semantic Scholar API
licence forbids redistributing its responses (see CONTRIBUTING.md, "Fixtures"), so the real
recordings live in `tests/fixtures_private/s2/` (private repository only; tests using them are
marked `@pytest.mark.private_fixtures`).

Each envelope here answers **the same request** as its private counterpart — same method, host,
path, scrubbed query, and (for the two `POST /paper/batch` envelopes, recorded in the request's
`body` field) the same request body — so fixture matching is unchanged.

## Provenance

Generated deterministically (seeded, stdlib only) by [`generate.py`](generate.py); the output is
committed and re-running the script reproduces it byte for byte:

```
python3 backend/tests/fixtures/s2/generate.py
```

For the papers identified in the requests (arXiv 1706.03762, arXiv 1810.04805, DOI
10.1038/nature12373, DOI 10.1038/nature09634) the plain bibliographic facts stay — title,
author names, year, venue, external ids (arXiv/DOI/PMID/PMCID), publication date — because they
are facts, also published openly by arXiv, Crossref and PubMed. Everything else is invented by
the generator: S2 paper ids (random 40-hex, seeded), MAG/CorpusId/DBLP/ACL ids, author ids,
abstracts, citation/reference counts, `openAccessPdf` metadata, and **every reference / citation
list entry** — invented titles and authors, DOIs under the reserved `10.5555/` test prefix,
invented citing sentences (`contexts`) and `intents`.

The JSON shape mirrors the recordings: same fields present or absent, same kinds of nulls and
empty values, same list lengths (41 and 63 references) and nesting, including the quirks the
client must handle — a `null` embedded `references` in one batch entry, id-less reference entries
(two with plausible titles, two sentence fragments the resolve step's junk filter drops), empty
`contexts`/`intents` lists, a `null` abstract, a CLOSED `openAccessPdf` with an empty url.

| File | Request |
|---|---|
| `GET_..._arXiv_1706_03762_fields_..._7641b661.json` | `GET /graph/v1/paper/arXiv:1706.03762?fields=...` |
| `GET_..._arXiv_1706_03762_references_..._24123190.json` | `GET /graph/v1/paper/arXiv:1706.03762/references?...&limit=100&offset=0` |
| `GET_..._arXiv_1810_04805_references_..._12d21836.json` | `GET /graph/v1/paper/arXiv:1810.04805/references?...&limit=100&offset=0` |
| `GET_..._DOI_10_1038_nature12373_fields_..._002567d9.json` | `GET /graph/v1/paper/DOI:10.1038/nature12373?fields=...` |
| `GET_..._DOI_10_1038_nature09634_fields_..._c3dff67e.json` | `GET /graph/v1/paper/DOI:10.1038/nature09634?fields=...` |
| `POST_..._batch_fields_..._181de166.json` | `POST /graph/v1/paper/batch?fields=...` (no `references.*`) |
| `POST_..._batch_fields_..._bc43d3b4.json` | `POST /graph/v1/paper/batch?fields=...,references.*` |

Attribution: Semantic Scholar (https://www.semanticscholar.org) is the source of the API shape
and of the bibliographic facts; the invented content is original to this test suite.
