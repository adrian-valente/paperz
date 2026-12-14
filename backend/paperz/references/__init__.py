"""Reference reconciliation and the LLM check of ambiguous references (design §6.2-§6.4).

The package is the deterministic layer plus the application of the LLM
verdicts. The submodules are imported directly (``paperz.references.triage`` etc.), not
through this package, to keep the import graph acyclic (``paperz.parsing.tei`` and
``paperz.pipeline.references`` import from here):

- :mod:`paperz.references.identifiers` - identifier validation (a DOI must match
  ``^10\\.\\d{4,9}/\\S+$`` after normalization, an arXiv id the new or old format); invalid
  identifiers from GROBID (table numbers read as a DOI) are dropped before anything else, and
  the stub-creation path refuses them as a backstop.
  :func:`~paperz.references.identifiers.extract_external_ids` reads the identifiers a raw
  reference's link and text carry (arXiv/DOI/PMID/PMCID), for the identifier-first stage.
- :mod:`paperz.references.web` - web-reference classification: a raw reference whose link is on
  a non-scholarly host and is not a PDF (blogs, GitHub, Hugging Face, press) is a **web**
  reference, never title-searched.
- :mod:`paperz.references.artifacts` - the parsing-artifact triage of GROBID references
  (results-table rows, appendix prompt text, author-contribution lists, model names): clear
  cases are dropped deterministically, borderline ones go to the LLM check.
- :mod:`paperz.references.pairing` - pairing of Semantic Scholar's reference list with
  GROBID's (by identifier, then normalized title, then fuzzy title plus first-author surname;
  years are weak evidence).
- :mod:`paperz.references.triage` - the plan over both lists (what becomes one edge, what is
  dropped, what is recorded as a pending check).
- :mod:`paperz.references.reconcile` - applying the plan to the database (used by the parse
  step, the re-derivation devtool and the eval tests).
- :mod:`paperz.references.checks` - the pending-check records (``reference_checks`` rows).
- :mod:`paperz.references.apply` - applying one LLM verdict (same_work / different_work /
  not_a_reference), including the stub-deletion rule.
- :mod:`paperz.references.display` - the server-side ``display_title`` of a citation edge.
- :mod:`paperz.references.citation_match` - the citation-key matcher (R3): matching a raw
  reference to a candidate work by first-author surname, year, venue, volume and first page —
  pure functions, no I/O; the ``reference-search`` job feeds it NCBI ECitMatch/ESummary and
  Crossref candidates.
"""
