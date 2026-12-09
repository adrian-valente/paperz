"""Interfaces shared across the backend packages (see "Parallel-work rules" in ``AGENTS.md``).

Frozen: changes need the integrator's approval and land as their own small PR. Modules:

- ``domain``: shared enums (statuses, kinds, sources, setting keys).
- ``sources``: identifiers, ``SourcePaper``/``SourceRef``, ``SourceClient``,
  ``TitleMatchSource``, ``PdfCandidateProvider``, ``SourceUnavailable``, the ``pdf.research``
  settings shape.
- ``pipeline``: ``Step``, ``StepContext``, ``StepResult``, ``Enqueuer``, priorities.
- ``events``: event models and the ``paperz_events`` channel.
- ``blobstore``: ``BlobStore`` and the content-key layout.
- ``repos``: cache, rate-limit and circuit-breaker storage used by the HTTP layer
  (``paperz.core.http``).
- ``auth``: ``AuthenticatedUser``, the caller returned by ``paperz.auth.deps.current_user``.
- ``errors``: ``ServiceUnavailable``, the base of every "wait, do not fail" error.
- ``parsing``: ``ParsedDocument``, ``GrobidClient`` and its errors.
- ``llm``: ``LlmClient``, prompt/cache/usage repos, default models.
- ``analysis``: ``AnalysisSubstep`` and the sub-step order of the ``analyze`` step.
- ``labels``: label/review-page enums, settings shapes and limits.
- ``search``: hybrid search modes, scopes, passage kinds, RRF constant and limits.
- ``annotations``: annotation colors, normalized page rects and limits.
- ``fakes``: in-memory implementations of all of the above, for tests.
"""
