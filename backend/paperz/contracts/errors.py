"""Errors shared by every external service the pipeline calls (sources, GROBID, LLM provider).

The step runner (``paperz.pipeline.base``) converts any :class:`ServiceUnavailable` into
``StepResult.defer(retry_after_s)``: the item goes back to ``queued`` without consuming an
attempt (design §6.7). ``SourceUnavailable`` (``contracts.sources``), ``GrobidUnavailable``
(``contracts.parsing``) and ``LlmUnavailable`` (``contracts.llm``) are its subclasses.
"""


class ServiceUnavailable(Exception):
    """A dependency cannot be called right now (breaker open, retries exhausted on 429/5xx,
    service down). The pipeline must wait, not fail.

    Subclasses set ``retry_after_s`` in their constructor.
    """

    retry_after_s: float
