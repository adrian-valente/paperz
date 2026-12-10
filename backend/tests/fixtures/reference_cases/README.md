# Reference reconciliation cases (invented)

A small **invented** counterpart of the private benchmark in
`backend/tests/fixtures_private/reference_eval/` (see its README). Everything here is
fiction written for this repository: the citing papers, the cited works, the author
names, the venues, the Semantic Scholar-shaped reference lists and the GROBID-shaped
TEI. DOIs are under the reserved `10.5555/` prefix and do not exist; the arXiv-style ids
(e.g. `2602.00111`) and the S2 ids do not exist either. No real paper, person,
organisation or API response is reproduced. Like the rest of the repository's test
fixtures, this material is released under the repository's licence.

The file format is the benchmark's (`papers/<name>.json` with `citing`, `tei_list_bibl`,
`grobid_refs`, `s2_refs`, `edges_before`, `s2_cache_key`, `s2_refs_source`, `name`, plus
`labels.jsonl` with the same label vocabulary: `reference` / `not_a_reference` /
`correct_link` / `wrong_link` / `duplicate_entry` / `noise`, with `same_as`, `kind` and
`note`). Items are addressed as `grobid:<xml:id>` and `s2:<index>`; `tei_list_bibl` can be
wrapped in a minimal TEI document to re-run the parser with new rules while keeping the
`grobid:<key>` addresses valid.

The tests run the same assertions over this set as over the private benchmark (the
benchmark papers are parametrized with `@pytest.mark.private_fixtures`), so the public
suite checks every behaviour the benchmark checks, on invented data. Each invented paper
covers specific cases:

- **`harness_notes`** — the showcase paper (the freehand analogue), fully labelled:
  - software and web references (a GitHub tool, a blog essay, a docs page) and paper /
    report references, paired by title, by identifier and by author overlap;
  - an arXiv id read as the year (`b4`: arXiv `1909.04321`, GROBID year `1909`, S2 year
    2019 — years are weak evidence, the id pair still agrees);
  - an exact-title duplicate with a mangled author list (`b5` / `s2:5`: `Ydy + 19]` —
    still agrees, no check);
  - a wrong link with the same title (`s2:3` "A quiet grind." 1999 medical editorial vs
    the written `b3` "The quiet grind" 2025 essay): a `link_check` whose payload carries
    the written entry as a **strong** title match (article-stripped equality) — the
    `contains-same_as` wrong_link mode;
  - a proceedings volume standing in for a paper (`s2:12`): a `link_check` with the
    explicit **no-written-evidence** marker — the other wrong_link mode;
  - same-title different works (`s2:6` / `b6`: Frey 2019 book vs Gewin 2005 article) and
    a software reference linked to a generic record (`s2:7` / `b7` "Anomaly detection"):
    `pair_mismatch` checks whose `different_work` splits the pair (the S2 link stays);
  - a reference cited twice (`s2:9`, an identifier-less S2 duplicate of `b2`/`s2:2`):
    merged into one edge, never a separate edge (`duplicate_entry`);
  - an id-less body-text fragment (`s2:11`): `noise`, dropped;
  - parsing artifacts, all labelled `not_a_reference`: a results-table row with junk
    author cells (`b11`), a junk-DOI fragment (`b12`), a model-name cell as title
    (`b13`), appendix instruction text (`b14`), section text (`b15`), an
    author-contribution list parsed as a title (`b16`), a subject-list row whose title
    GROBID duplicated into the venue (`b17`), a numeric table row dropped at parse time
    (`b19`), and a gray entry — a plausible title with no identity at all (`b18`,
    routed as an `artifact_check`);
  - genuine references whose title GROBID lost, kept on their authors (`b8`) or their
    arXiv id (`b9`).
- **`clean_control`** — 25 references, every one genuine and deterministically paired:
  nothing dropped, nothing routed to the LLM check (the clean control).
- **`live_case`** — a paper seeded the way the live database had it before the
  reconciliation (`edges_before` with linked stubs, a duplicate stub of the same work, an
  invalid-identifier junk stub, raw artifact edges) plus its stored TEI and S2 cache
  entry: the `reconcile_refs` devtool's apply keeps the links, attaches no foreign title
  to a linked edge, and is idempotent.
- **`keep_links`** — the R6c keep cases: two genuinely cited S2 links routed as
  `link_check`s whose payloads must NOT present a strong written title match — one with
  an unrelated nearest written entry (`s2:0` "A multigrid primer" vs the primer book
  `b0`, a near miss), one with no written evidence at all (`s2:1`, a venue-like
  record).
