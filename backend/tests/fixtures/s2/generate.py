#!/usr/bin/env python3
"""Deterministic generator for the synthetic Semantic Scholar envelopes in this directory.

The real API responses recorded by ``paperz.devtools.record_fixtures`` live in
``tests/fixtures_private/s2/`` (the Semantic Scholar API licence forbids redistributing its
output; see ``docs/open-source-audit.md`` T5). The envelopes here are **synthetic**: they answer
exactly the same requests (same method, host, path and scrubbed query — and, for the two POST
batch envelopes, the same request body) so fixture matching works unchanged, but every value
that is not a plain bibliographic fact is invented:

- plain bibliographic facts (title, author names, year, venue, external ids such as the arXiv id,
  DOI, PMID and PMCID of the identified paper) stay — they are facts, also published openly by
  arXiv, Crossref and PubMed;
- everything else is invented by this script: paper ids (random 40-hex, seeded), MAG/CorpusId/DBLP
  ids, author ids, abstracts, TLDR-like disclaimers, citation/reference counts, fields of study and
  **every reference and citation list entry** (invented titles and authors, DOIs under the
  ``10.5555/`` test prefix, invented citing sentences ("contexts") and intents).

The JSON *shape* mirrors the recorded envelopes: same fields present or absent, the same kinds of
nulls and empty values, similar list lengths and nesting, so the client meets the same quirks
(null ``references`` in a batch entry, id-less reference entries — one with a plausible title,
one with a sentence-fragment title that the resolve step's junk filter drops — empty ``contexts``,
``null`` abstract, CLOSED ``openAccessPdf`` with an empty url, ...).

Run with any Python 3.12+ (stdlib only), from anywhere:

    python3 backend/tests/fixtures/s2/generate.py

The output is committed; re-running must reproduce it byte for byte (seeded, no clock, no
network). See ``README.md`` in this directory for the provenance of each envelope.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any

SEED = "paperz-tests-fixtures-s2-synthetic-v1"
OUT_DIR = Path(__file__).resolve().parent

HOST = "api.semanticscholar.org"
GRAPH = "/graph/v1"
PAPER_FIELDS_Q = (
    "fields=title%2Cauthors%2Cyear%2Cvenue%2Cabstract%2CexternalIds%2CopenAccessPdf%2Curl%2C"
    "publicationDate%2CreferenceCount"
)
REFERENCE_FIELDS_Q = (
    "fields=title%2Cauthors%2Cyear%2Cvenue%2CexternalIds%2CisInfluential%2Ccontexts%2Cintents"
    "&limit=100&offset=0"
)
BATCH_FIELDS_Q = (
    PAPER_FIELDS_Q
    + "%2Creferences.paperId%2Creferences.externalIds%2Creferences.title%2Creferences.year"
    "%2Creferences.authors"
)

# The request body the two recorded POST /paper/batch envelopes answered (order matters: the
# response list is positional).
BATCH_IDS = ["DOI:10.1038/nature12373", "arXiv:1706.03762"]

# --- deterministic helpers -------------------------------------------------------------


def _digest(*parts: object) -> str:
    key = SEED + "|" + "|".join(str(p) for p in parts)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _rng(*parts: object) -> random.Random:
    return random.Random(_digest(*parts))


def _hex40(*parts: object) -> str:
    """A synthetic S2 paper id: 40 hex chars, seeded."""
    return _digest(*parts)[:40]


def _hex(n: int, *parts: object) -> str:
    return _digest(*parts)[:n]


# --- invented vocabularies ---------------------------------------------------------------

_FIRST = [
    "Ada",
    "Bruno",
    "Cleo",
    "Dario",
    "Elif",
    "Felix",
    "Greta",
    "Hana",
    "Ivo",
    "Juna",
    "Kofi",
    "Lena",
    "Milan",
    "Nia",
    "Omar",
    "Pia",
    "Ravi",
    "Sana",
    "Tomas",
    "Uma",
    "Viktor",
    "Wren",
    "Xiu",
    "Yusuf",
    "Zora",
]
_LAST = [
    "Alvarez",
    "Bianchi",
    "Costa",
    "Dube",
    "Eklund",
    "Fischer",
    "Gallo",
    "Haddad",
    "Iversen",
    "Jensen",
    "Keller",
    "Larsen",
    "Meyer",
    "Novak",
    "Olsen",
    "Petrov",
    "Quist",
    "Rossi",
    "Silva",
    "Tanaka",
    "Ueda",
    "Vargas",
    "Weber",
    "Yilmaz",
    "Zhou",
]
_TITLE_A = [
    "Attention",
    "Retrieval",
    "Gating",
    "Contrastive Learning",
    "Curriculum Design",
    "Memory",
    "Distillation",
    "Pruning",
    "Quantization",
    "Neural Architecture Search",
    "Self-Supervised Pretraining",
    "Few-Shot Adaptation",
    "Hierarchical Policies",
    "World Models",
    "Tool Use",
    "Long-Context Modeling",
    "Sparse Experts",
    "Mixture-of-Depths",
]
_TITLE_B = [
    "with Synthetic Supervision",
    "at Scale",
    "for Low-Resource Settings",
    "via Sparse Experts",
    "for Streaming Data",
    "with Learned Indexes",
    "in the Presence of Noise",
    "for Structured Prediction",
    "under Distribution Shift",
    "with Human Feedback",
    "on a Synthetic Benchmark",
    "for Open-Vocabulary Tasks",
]
_VENUES = [
    "Synthetic Conference on Learning Representations",
    "Transactions on Synthetic Machine Learning",
    "Journal of Invented Results",
    "arXiv preprint",
    "Workshop on Synthetic Data",
    "",
]
_CONTEXTS = [
    "We compare our synthetic system against {ref} and observe the same overall trend.",
    "Following {ref}, we adopt the same evaluation protocol on the synthetic suite.",
    "As in {ref}, the model is trained with a synthetic reconstruction objective.",
    "The authors of {ref} report a similar effect on a different synthetic benchmark.",
    "We build directly on the method introduced in {ref}.",
    "{ref} motivates our choice of synthetic baselines.",
    "Unlike {ref}, we do not rely on external supervision at any stage.",
    "We reuse the synthetic dataset introduced in {ref} for our main experiments.",
    "Our setup differs from {ref} mainly in the synthetic tokenizer we use.",
    "See {ref} for a discussion of the limitations of fixed synthetic workflows.",
]
_INTENTS = [
    ["background"],
    ["methodology"],
    ["background", "methodology"],
    ["result"],
    ["background", "methodology", "result"],
    [],
]
# externalIds key-set patterns, cycled through (paperId is always present unless id-less).
_EXT_PATTERNS: list[tuple[str, ...]] = [
    ("ArXiv", "CorpusId", "DBLP", "DOI", "MAG"),
    ("ACL", "ArXiv", "CorpusId", "DBLP", "DOI", "MAG"),
    ("ACL", "CorpusId", "DBLP", "MAG"),
    ("ACL", "CorpusId", "DBLP", "DOI", "MAG"),
    ("CorpusId", "DBLP", "DOI", "MAG", "PubMed"),
    ("CorpusId", "MAG"),
    ("CorpusId", "DOI", "MAG"),
    ("CorpusId",),
]
_DISCLAIMER = (
    "Synthetic record generated by tests/fixtures/s2/generate.py; not a Semantic Scholar "
    "response. Bibliographic facts of the identified paper are real; everything else is invented."
)


def _author(rng: random.Random) -> dict[str, str]:
    return {
        "authorId": str(rng.randrange(1_000_000, 999_999_999)),
        "name": f"{rng.choice(_FIRST)} {rng.choice(_LAST)}",
    }


def _authors(rng: random.Random, n: int) -> list[dict[str, str]]:
    return [_author(rng) for _ in range(n)]


def _invented_title(rng: random.Random) -> str:
    kind = rng.randrange(10)
    if kind < 6:
        return f"{rng.choice(_TITLE_A)} {rng.choice(_TITLE_B)}"
    if kind < 8:
        return f"A Synthetic Study of {rng.choice(_TITLE_A)}"
    return f"On the {rng.choice(_TITLE_B)} of Synthetic Systems"


def _invented_contexts(rng: random.Random) -> list[str]:
    r = rng.random()
    if r < 0.25:
        return []
    n = 1 if r < 0.7 else rng.randrange(2, 8)
    return [
        rng.choice(_CONTEXTS).format(ref=f"the cited work [{_hex(4, 'ref', i)}]") for i in range(n)
    ]


def _external_ids(rng: random.Random, pattern: tuple[str, ...], seed: str) -> dict[str, Any]:
    ext: dict[str, Any] = {}
    for key in pattern:
        if key == "DOI":
            ext[key] = f"10.5555/{_hex(12, seed, 'doi')}"  # reserved test DOI prefix
        elif key == "ArXiv":
            ext[key] = f"{rng.randrange(20, 27):02d}{rng.randrange(10_000, 99_999)}"
        elif key == "PubMed":
            ext[key] = str(rng.randrange(30_000_000, 39_999_999))
        elif key == "CorpusId":
            ext[key] = rng.randrange(1, 200_000_000)
        elif key == "MAG":
            ext[key] = str(rng.randrange(1_000_000_000, 2_999_999_999))
        elif key == "DBLP":
            ext[key] = f"conf/synth{rng.randrange(1, 99)}/{_hex(8, seed, 'dblp')}"
        elif key == "ACL":
            ext[key] = f"S{rng.randrange(20, 27)}-{_hex(6, seed, 'acl')}"
    return ext


# Sentence fragments of a citing paper that S2 sometimes stores as id-less "references"; the
# resolve step's junk filter (is_plausible_reference_title) drops these. Two shapes, as in the
# recordings: a "We provide ... in the following" fragment and a "2016) rather than ..." one.
_JUNK_TITLES = [
    "We provide synthetic examples of the evaluation tasks in the following",
    (
        "2016) rather than the standard activation, we use synthetic gating. The synthetic loss "
        "is the sum of both terms"
    ),
]


def _cited_paper(
    rng: random.Random, index: int, *, id_less: bool = False, junk: bool = False
) -> dict[str, Any]:
    seed = f"cited-{index}"
    if id_less:
        title = _JUNK_TITLES[index % len(_JUNK_TITLES)] if junk else _invented_title(rng)
        return {
            "paperId": None,
            "externalIds": None,
            "title": title,
            "venue": "" if junk else rng.choice(_VENUES),
            "year": None if junk else rng.randrange(2008, 2026),
            "authors": [],
        }
    pattern = _EXT_PATTERNS[index % len(_EXT_PATTERNS)]
    # One long author list, as S2 sometimes has:
    n_authors = 31 if index % 29 == 7 else rng.randrange(1, 9)
    return {
        "paperId": _hex40(seed),
        "externalIds": _external_ids(rng, pattern, seed),
        "title": _invented_title(rng),
        "venue": rng.choice(_VENUES),
        "year": None if index % 23 == 11 else rng.randrange(2008, 2026),
        "authors": _authors(rng, n_authors),
    }


def _reference_item(
    rng: random.Random, index: int, *, id_less: bool = False, junk: bool = False
) -> dict[str, Any]:
    return {
        "citedPaper": _cited_paper(rng, index, id_less=id_less, junk=junk),
        "contexts": [] if id_less else _invented_contexts(rng),
        "intents": [] if id_less else rng.choice(_INTENTS),
        "isInfluential": rng.random() < 0.3,
    }


def _references_body(
    *,
    citing: dict[str, Any],
    count: int,
    id_less: list[tuple[int, bool]],  # (index, junk)
) -> dict[str, Any]:
    id_less_map = dict(id_less)
    data = [
        _reference_item(
            _rng("ref-item", citing["title"], i),
            i,
            id_less=i in id_less_map,
            junk=id_less_map.get(i, False),
        )
        for i in range(count)
    ]
    return {"offset": 0, "citingPaperInfo": citing, "data": data}


# --- the identified papers (plain bibliographic facts stay) -------------------------------

ATTENTION_AUTHORS = [
    "Ashish Vaswani",
    "Noam Shazeer",
    "N. Parmar",
    "J. Uszkoreit",
    "L. Jones",
    "Aidan N. Gomez",
    "L. Kaiser",
    "I. Polosukhin",
]
THERMOMETRY_AUTHORS = [
    "G. Kucsko",
    "P. Maurer",
    "N. Yao",
    "Michael Kubo",
    "H. Noh",
    "Peggy Lo",
    "Hongkun Park",
    "M. Lukin",
]
HOURGLASS_AUTHORS = [
    "Alex T. Kalinka",
    "Karolina Varga",
    "D. Gerrard",
    "S. Preibisch",
    "D. Corcoran",
    "Julia Jarrells",
    "U. Ohler",
    "C. Bergman",
    "P. Tomančák",
]
BERT_CITING_AUTHORS = ["J. Devlin", "Ming-Wei Chang", "Kenton Lee", "K. Toutanova"]


def _named_authors(rng: random.Random, names: list[str]) -> list[dict[str, str]]:
    return [
        {"authorId": str(rng.randrange(1_000_000, 999_999_999)), "name": name} for name in names
    ]


def _paper(
    *,
    paper_id: str,
    external_ids: dict[str, Any],
    title: str,
    venue: str,
    year: int,
    reference_count: int,
    open_access_pdf: dict[str, Any],
    publication_date: str,
    authors: list[dict[str, str]],
    abstract: str | None,
) -> dict[str, Any]:
    return {
        "paperId": paper_id,
        "externalIds": external_ids,
        "url": f"https://www.semanticscholar.org/paper/{paper_id}",
        "title": title,
        "venue": venue,
        "year": year,
        "referenceCount": reference_count,
        "openAccessPdf": open_access_pdf,
        "publicationDate": publication_date,
        "authors": authors,
        "abstract": abstract,
    }


def attention_paper(rng: random.Random) -> dict[str, Any]:
    paper_id = _hex40("paper", "arXiv:1706.03762")
    return _paper(
        paper_id=paper_id,
        external_ids={
            "MAG": str(rng.randrange(1_000_000_000, 2_999_999_999)),
            "DBLP": f"conf/synth/{_hex(8, 'attention', 'dblp')}",
            "ArXiv": "1706.03762",
            "DOI": "10.48550/arXiv.1706.03762",
            "CorpusId": rng.randrange(1, 200_000_000),
        },
        title="Attention is All you Need",
        venue="Neural Information Processing Systems",
        year=2017,
        reference_count=41,  # matches the synthetic /references list below
        open_access_pdf={
            "url": "https://arxiv.org/pdf/1706.03762",
            "status": "CLOSED",
            "license": None,
            "disclaimer": _DISCLAIMER,
        },
        publication_date="2017-06-12",
        authors=_named_authors(rng, ATTENTION_AUTHORS),
        abstract=(
            "This synthetic record stands in for a recorded Semantic Scholar response. It "
            "describes a sequence transduction model built on attention alone: an "
            "encoder-decoder architecture in which every position attends to every other "
            "position, dispensing with recurrence and convolutions entirely."
        ),
    )


def thermometry_paper(rng: random.Random) -> dict[str, Any]:
    paper_id = _hex40("paper", "DOI:10.1038/nature12373")
    return _paper(
        paper_id=paper_id,
        external_ids={
            "MAG": str(rng.randrange(1_000_000_000, 2_999_999_999)),
            "ArXiv": "1304.1068",
            "PubMedCentral": "4221854",  # S2 reports PubMedCentral as the bare number
            "DOI": "10.1038/nature12373",
            "CorpusId": rng.randrange(1, 200_000_000),
            "PubMed": "23903748",
        },
        title="Nanometer scale thermometry in a living cell",
        venue="Nature",
        year=2013,
        reference_count=43,
        open_access_pdf={
            "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC4221854/",
            "status": "GREEN",
            "license": None,
            "disclaimer": _DISCLAIMER,
        },
        publication_date="2013-04-03",
        authors=_named_authors(rng, THERMOMETRY_AUTHORS),
        abstract=(
            "Synthetic abstract: we demonstrate a nanoscale thermometry scheme in a synthetic "
            "living-cell phantom and discuss how local heat sources can be mapped with "
            "sub-degree resolution over a wide temperature range."
        ),
    )


def hourglass_paper(rng: random.Random) -> dict[str, Any]:
    paper_id = _hex40("paper", "DOI:10.1038/nature09634")
    return _paper(
        paper_id=paper_id,
        external_ids={
            "MAG": str(rng.randrange(1_000_000_000, 2_999_999_999)),
            "DOI": "10.1038/nature09634",
            "CorpusId": rng.randrange(1, 200_000_000),
            "PubMed": "21150996",
        },
        title="Gene expression divergence recapitulates the developmental hourglass model",
        venue="Nature",
        year=2010,
        reference_count=55,
        open_access_pdf={"url": "", "status": "CLOSED", "license": None, "disclaimer": _DISCLAIMER},
        publication_date="2010-12-09",
        authors=_named_authors(rng, HOURGLASS_AUTHORS),
        abstract=None,  # elided by the publisher, as in the recorded envelope
    )


def attention_citing(rng: random.Random) -> dict[str, Any]:
    return {
        "openAccessPdf": {
            "url": "https://arxiv.org/pdf/1706.03762",
            "status": "CLOSED",
            "license": None,
            "disclaimer": _DISCLAIMER,
        },
        "title": "Attention is All you Need",
        "authors": _named_authors(rng, ATTENTION_AUTHORS),
    }


def bert_citing(rng: random.Random) -> dict[str, Any]:
    return {
        "openAccessPdf": {
            "url": "https://doi.org/10.18653/v1/n19-1423",
            "status": "HYBRID",
            "license": "CCBY",
            "disclaimer": _DISCLAIMER,
        },
        "title": "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
        "authors": _named_authors(rng, BERT_CITING_AUTHORS),
    }


# --- envelope writing ----------------------------------------------------------------------


def _envelope(request: dict[str, Any], body: Any, note: str) -> dict[str, Any]:
    return {
        "request": request,
        "response": {
            "status": 200,
            "content_type": "application/json",
            "body": json.dumps(body),
        },
        "note": note,
    }


def _write(name: str, envelope: dict[str, Any]) -> None:
    (OUT_DIR / name).write_text(json.dumps(envelope, indent=2, ensure_ascii=True) + "\n")


NOTE = (
    "synthetic envelope generated by tests/fixtures/s2/generate.py (seed "
    f"{SEED}); answers the same request as the recorded envelope kept in "
    "tests/fixtures_private/s2/ (same method, host, path, scrubbed query and request body). "
    "Bibliographic facts of the identified paper are real; every other value is invented."
)


def main() -> None:
    rng = _rng("papers")
    attention = attention_paper(rng)
    thermometry = thermometry_paper(rng)
    hourglass = hourglass_paper(rng)

    attention_cit = attention_citing(rng)
    bert_cit = bert_citing(rng)

    # 41 references for arXiv:1706.03762 (same length as the recording): 39 with ids, 2 id-less
    # (one plausible title kept as a raw citation, one sentence fragment dropped by the junk
    # filter).
    attention_refs = _references_body(
        citing=attention_cit, count=41, id_less=[(39, False), (40, True)]
    )
    # 63 references for arXiv:1810.04805: 59 with ids, 4 id-less (2 plausible, 2 fragments).
    bert_refs = _references_body(
        citing=bert_cit, count=63, id_less=[(59, False), (60, False), (61, True), (62, True)]
    )

    _write(
        "GET_api_semanticscholar_org_graph_v1_paper_arXiv_1706_03762_fields_title_2Cauthors_2Cyear__7641b661.json",
        _envelope(
            {
                "method": "GET",
                "url": f"https://{HOST}{GRAPH}/paper/arXiv:1706.03762?{PAPER_FIELDS_Q}",
            },
            attention,
            NOTE,
        ),
    )
    _write(
        "GET_api_semanticscholar_org_graph_v1_paper_arXiv_1706_03762_references_fields_title_2Cauth_24123190.json",
        _envelope(
            {
                "method": "GET",
                "url": (
                    f"https://{HOST}{GRAPH}/paper/arXiv:1706.03762/references?{REFERENCE_FIELDS_Q}"
                ),
            },
            attention_refs,
            NOTE,
        ),
    )
    _write(
        "GET_api_semanticscholar_org_graph_v1_paper_arXiv_1810_04805_references_fields_title_2Cauth_12d21836.json",
        _envelope(
            {
                "method": "GET",
                "url": (
                    f"https://{HOST}{GRAPH}/paper/arXiv:1810.04805/references?{REFERENCE_FIELDS_Q}"
                ),
            },
            bert_refs,
            NOTE,
        ),
    )
    _write(
        "GET_api_semanticscholar_org_graph_v1_paper_DOI_10_1038_nature12373_fields_title_2Cauthors__002567d9.json",
        _envelope(
            {
                "method": "GET",
                "url": f"https://{HOST}{GRAPH}/paper/DOI:10.1038/nature12373?{PAPER_FIELDS_Q}",
            },
            thermometry,
            NOTE,
        ),
    )
    _write(
        "GET_api_semanticscholar_org_graph_v1_paper_DOI_10_1038_nature09634_fields_title_2Cauthors__c3dff67e.json",
        _envelope(
            {
                "method": "GET",
                "url": f"https://{HOST}{GRAPH}/paper/DOI:10.1038/nature09634?{PAPER_FIELDS_Q}",
            },
            hourglass,
            NOTE,
        ),
    )
    # POST /paper/batch without references.* fields: one paper object per requested id, no
    # "references" key at all (as in the recording).
    batch_plain = [thermometry, attention]
    _write(
        "POST_api_semanticscholar_org_graph_v1_paper_batch_fields_title_2Cauthors_2Cyear_2Cvenue_2C_181de166.json",
        _envelope(
            {
                "method": "POST",
                "url": f"https://{HOST}{GRAPH}/paper/batch?{PAPER_FIELDS_Q}",
                "body": json.dumps({"ids": BATCH_IDS}),
            },
            batch_plain,
            NOTE,
        ),
    )
    # POST /paper/batch with references.* fields: the first requested paper's list was elided
    # (null) by S2, the second's is embedded (bare paper objects, no contexts/intents).
    batch_refs = [
        {**thermometry, "references": None},
        {**attention, "references": [item["citedPaper"] for item in attention_refs["data"]]},
    ]
    _write(
        "POST_api_semanticscholar_org_graph_v1_paper_batch_fields_title_2Cauthors_2Cyear_2Cvenue_2C_bc43d3b4.json",
        _envelope(
            {
                "method": "POST",
                "url": f"https://{HOST}{GRAPH}/paper/batch?{BATCH_FIELDS_Q}",
                "body": json.dumps({"ids": BATCH_IDS}),
            },
            batch_refs,
            NOTE,
        ),
    )
    print(f"wrote {len(list(OUT_DIR.glob('*.json')))} synthetic envelopes to {OUT_DIR}")


if __name__ == "__main__":
    main()
