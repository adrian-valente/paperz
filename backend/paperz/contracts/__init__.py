"""Cross-task interfaces (planning/2026-11-26-sprint.md, planning/2026-11-28-sprint-2.md,
planning/2026-11-30-sprint-3.md and planning/2026-12-04-sprint-4.md, "Parallel-work rules").

Owned by T0 and frozen: changes need the integrator's approval and land as their own small PR.
Modules:

- ``domain``: shared enums (statuses, kinds, sources, setting keys).
- ``sources``: identifiers, ``SourcePaper``/``SourceRef``, ``SourceClient``,
  ``TitleMatchSource``, ``PdfCandidateProvider``, ``SourceUnavailable``, the ``pdf.research``
  settings shape (sprint 4).
- ``pipeline``: ``Step``, ``StepContext``, ``StepResult``, ``Enqueuer``, priorities.
- ``events``: event models and the ``paperz_events`` channel.
- ``blobstore``: ``BlobStore`` and the content-key layout.
- ``repos``: cache, rate-limit and circuit-breaker storage used by T3.
- ``auth``: ``AuthenticatedUser``, the caller returned by ``paperz.auth.deps.current_user`` (T2).
- ``errors``: ``ServiceUnavailable``, the base of every "wait, do not fail" error (sprint 2).
- ``parsing``: ``ParsedDocument``, ``GrobidClient`` and its errors (sprint 2).
- ``llm``: ``LlmClient``, prompt/cache/usage repos, default models (sprint 2).
- ``analysis``: ``AnalysisSubstep`` and the sub-step order of the ``analyze`` step (sprint 2).
- ``labels``: label/review-page enums, settings shapes and limits (sprint 3,
  planning/2026-11-30-sprint-3.md).
- ``search``: hybrid search modes, scopes, passage kinds, RRF constant and limits (sprint 4).
- ``annotations``: annotation colors, normalized page rects and limits (sprint 4).
- ``fakes``: in-memory implementations of all of the above, for tests.
"""
