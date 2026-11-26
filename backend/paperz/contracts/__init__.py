"""Cross-task interfaces for sprint 1 (planning/2026-11-26-sprint.md, "Parallel-work rules").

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
- ``fakes``: in-memory implementations of all of the above, for tests.
"""
