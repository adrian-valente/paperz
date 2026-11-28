"""Cross-task interfaces (planning/2026-11-26-sprint.md and planning/2026-11-28-sprint-2.md,
"Parallel-work rules").

Owned by T0 and frozen: changes need the integrator's approval and land as their own small PR.
Modules:

- ``domain``: shared enums (statuses, kinds, sources, setting keys).
- ``sources``: identifiers, ``SourcePaper``/``SourceRef``, ``SourceClient``,
  ``PdfCandidateProvider``, ``SourceUnavailable``.
- ``pipeline``: ``Step``, ``StepContext``, ``StepResult``, ``Enqueuer``, priorities.
- ``events``: event models and the ``paperz_events`` channel.
- ``blobstore``: ``BlobStore`` and the content-key layout.
- ``repos``: cache, rate-limit and circuit-breaker storage used by T3.
- ``auth``: ``AuthenticatedUser``, the caller returned by ``paperz.auth.deps.current_user`` (T2).
- ``errors``: ``ServiceUnavailable``, the base of every "wait, do not fail" error (sprint 2).
- ``parsing``: ``ParsedDocument``, ``GrobidClient`` and its errors (sprint 2).
- ``llm``: ``LlmClient``, prompt/cache/usage repos, default models (sprint 2).
- ``analysis``: ``AnalysisSubstep`` and the sub-step order of the ``analyze`` step (sprint 2).
- ``fakes``: in-memory implementations of all of the above, for tests.
"""
