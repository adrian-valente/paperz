"""The ``extract_artifacts`` analysis sub-step (design §6.4; planning T21b).

The LLM pass over the paper's **availability sections** (``paper_sections`` with kind
``data_availability`` / ``code_availability``) plus the **regex candidates** left by T20's parse
step (``artifacts`` rows with ``source = regex_extracted``, the matched string in ``label``).
One structured call classifies every candidate as dataset / code / supplementary / irrelevant,
adds a short label, and may add URLs found in the availability sections that the regex pass
missed.

Write semantics (binding; see the ``Artifact`` docstring in :mod:`paperz.models.papers`):

- A candidate the LLM judges **irrelevant** (e.g. a cited tool's repository is not this paper's
  code) is **deleted**; a re-parse re-runs the regex pass and re-creates it.
- A candidate the LLM **keeps** is updated in place and its ``source`` becomes ``llm_extracted``:
  the row is the verdict, so there is at most one artifact per ``(paper_id, url)``. The verdict's
  ``reference`` (URL, DOI or accession) is stored in ``url`` **as a usable, normalized link**:
  DOIs and accessions are mapped to their resolver URLs and repository URLs are normalized by
  :func:`resolver_url` (which reuses T20's regex-pass URL builders, so a ``.git``/``www.`` variant
  of a candidate's URL maps to the same link), and the raw identifier is kept in ``label``. That
  makes the dedupe key a link and stable across runs — duplicate verdict references update the
  row written earlier in the same loop instead of inserting twins; ``label`` carries the LLM's
  human-readable name (plus the raw identifier when it differs from the link).
- References the LLM adds from the availability sections are inserted as new
  ``source = llm_extracted`` artifacts, deduplicated by the same key against **all** existing
  artifacts of the paper (an existing ``llm_extracted`` row is updated, anything else blocks the
  insert so no duplicate appears).
- ``human`` / ``upload`` artifacts are **never touched** — not updated, not deleted, and they
  block insertion of a duplicate.
- ``artifacts`` carries no version columns, so prompt/taxonomy edits do not mark it stale;
  instead :meth:`ExtractArtifactsSubstep.is_current` is input-driven: current when there is
  nothing to do (no availability sections and no regex candidates — then :meth:`run` makes no LLM
  call at all), or when at least one ``llm_extracted`` artifact exists and every regex candidate
  is covered by an ``llm_extracted`` row with the same key (a re-parse that re-created candidates
  therefore makes the sub-step run again).

``LlmUnavailable`` propagates (the runner defers the item); ``LlmError`` fails it. The sub-step
writes only in ``ctx.session`` and never commits.
"""

import json
import logging
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import ArtifactKind, LlmTask, SectionKind, SourceName
from paperz.contracts.llm import PromptTemplate as ContractPromptTemplate
from paperz.contracts.parsing import ParsedSection
from paperz.llm.defaults import DEFAULT_TEMPLATES_BY_TASK
from paperz.llm.prompts import prompt_version, render_prompt
from paperz.models.analysis import PaperSection
from paperz.models.llm import PromptTemplate
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.artifacts_regex import extract_artifact_hits
from paperz.pipeline.steps.analyze.common import latest_summary
from paperz.schemas.llm_outputs import ExtractArtifactsOutput, LlmArtifactKind

__all__ = ["ExtractArtifactsSubstep", "resolver_url"]

logger = logging.getLogger(__name__)

#: Section kinds treated as availability sections (design §6.4).
AVAILABILITY_KINDS = (SectionKind.DATA_AVAILABILITY, SectionKind.CODE_AVAILABILITY)

_URL_HOST_RE = re.compile(r"^https?://(?:github\.com|gitlab\.com|huggingface\.co)/", re.IGNORECASE)
_DATASET_DOI_RE = re.compile(
    r"^(?:https?://doi\.org/)?10\.\d{4,9}/(?:m9\.)?(?:zenodo\.|figshare\.|dryad\.|osf\.)\S+",
    re.IGNORECASE,
)


def _match_type(reference: str) -> str:
    """The regex-pass category of a candidate reference, for the prompt's ``match_type``
    (mirrors T17's eval-harness regex pass: url / dataset_doi / accession)."""
    if _URL_HOST_RE.match(reference):
        return "url"
    if _DATASET_DOI_RE.match(reference):
        return "dataset_doi"
    return "accession"


def _reference_of(artifact: Artifact) -> str:
    """The candidate's reference string: its URL, else the matched string in ``label``."""
    return artifact.url or artifact.label or str(artifact.id)


def resolver_url(reference: str) -> str | None:
    """Map a raw reference string to a usable, normalized link, reusing T20's regex-pass URL
    builders (:func:`paperz.pipeline.artifacts_regex.extract_artifact_hits` over the single
    reference as a one-line section).

    When the whole reference is one regex hit (a bare DOI, an accession, a repository URL with
    its scheme), the hit's normalized URL is returned: dataset DOIs become ``https://doi.org/...``,
    accessions become their resolver URLs (GEO/SRA/ENA/ArrayExpress/ProteomeXchange/PDB), and
    repository URLs are normalized the same way T20's pass normalizes them (``.git``/``www.``
    stripped), so a verdict echoing ``https://github.com/o/r.git`` maps to the same link as a
    candidate stored as ``https://github.com/o/r``. Any other ``http(s)`` URL passes through
    unchanged; anything unrecognized returns ``None`` (the caller then keeps the raw string)."""
    reference = reference.strip()
    if reference.lower().startswith("doi:"):
        reference = reference[4:].strip()
    if not reference:
        return None
    hits = extract_artifact_hits([ParsedSection(ordinal=0, kind=SectionKind.OTHER, text=reference)])
    for hit in hits:
        if hit.match.lower() == reference.lower():
            return hit.url  # the reference IS the hit: return its normalized resolver/repo URL
    if reference.startswith(("http://", "https://")):
        return reference
    return None


def _dedupe_key(url: str | None, label: str | None) -> str:
    """The ``(paper_id, url)`` dedupe key of an artifact, falling back to the label/reference so
    accessions and DOIs (no URL) do not collide on ``None``. Non-URL keys (raw accessions/DOIs)
    are normalized through :func:`resolver_url` when possible, so a candidate keyed by its raw
    identifier and the verdict row keyed by its resolver URL are the same key."""
    raw = (url or label or "").strip()
    if raw and not raw.startswith(("http://", "https://")):
        resolved = resolver_url(raw)
        if resolved is not None:
            return resolved
    return raw


async def _active_template(session: AsyncSession, task: LlmTask) -> ContractPromptTemplate:
    """The active ``prompt_templates`` row for ``task`` as the frozen contract template; the
    shipped T17 default when the table has no active row (same fallback as the eval harness)."""
    row = (
        await session.execute(
            select(PromptTemplate).where(
                PromptTemplate.task == task, PromptTemplate.active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        return ContractPromptTemplate(
            task=row.task, version=row.version, system=row.system, user=row.user
        )
    return DEFAULT_TEMPLATES_BY_TASK[task]


async def _availability_sections(session: AsyncSession, paper_id: UUID) -> list[PaperSection]:
    return list(
        (
            await session.execute(
                select(PaperSection)
                .where(PaperSection.paper_id == paper_id, PaperSection.kind.in_(AVAILABILITY_KINDS))
                .order_by(PaperSection.ordinal)
            )
        )
        .scalars()
        .all()
    )


async def _availability_inputs(session: AsyncSession, paper_id: UUID) -> list[dict[str, str]]:
    """The availability texts the LLM judges candidates against: the paper's availability
    sections, plus the ``*_availability`` fields of its latest summary (when the paper states
    "code and models are available at ..." outside an availability section, e.g. in the
    introduction, only the summary carries that statement)."""
    inputs = [
        {
            "heading": section.heading or section.kind.value,
            "kind": section.kind.value,
            "text": section.text,
        }
        for section in await _availability_sections(session, paper_id)
    ]
    summary = await latest_summary(session, paper_id)
    if summary is not None:
        for field, value in sorted((summary.content or {}).items()):
            if not field.endswith("_availability"):
                continue
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if value is None or not text.strip():
                continue
            inputs.append(
                {
                    "heading": f"Summary: {field.replace('_', ' ')}",
                    "kind": field,
                    "text": text,
                }
            )
    return inputs


async def _regex_candidates(session: AsyncSession, paper_id: UUID) -> list[Artifact]:
    """T20's regex-pass hits for this paper (``source = regex_extracted``), stable order."""
    return list(
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.paper_id == paper_id, Artifact.source == SourceName.REGEX_EXTRACTED)
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        .scalars()
        .all()
    )


async def _llm_artifacts(session: AsyncSession, paper_id: UUID) -> list[Artifact]:
    return list(
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.paper_id == paper_id, Artifact.source == SourceName.LLM_EXTRACTED)
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        .scalars()
        .all()
    )


class ExtractArtifactsSubstep:
    """The ``extract_artifacts`` sub-step of ``analyze`` (implements ``AnalysisSubstep``)."""

    name = AnalysisSubstepName.EXTRACT_ARTIFACTS

    async def is_current(self, ctx: AnalysisContext) -> bool:
        """Input-driven currency (artifacts carry no version columns, see module docstring): true
        when there is nothing to extract, or every regex candidate is covered by an
        ``llm_extracted`` artifact and at least one exists."""
        session = ctx.session
        sections = await _availability_inputs(session, ctx.paper_id)
        candidates = await _regex_candidates(session, ctx.paper_id)
        if not sections and not candidates:
            return True
        llm_rows = await _llm_artifacts(session, ctx.paper_id)
        if not llm_rows:
            return False
        llm_keys = {_dedupe_key(row.url, row.label) for row in llm_rows}
        return all(_dedupe_key(c.url, c.label) in llm_keys for c in candidates)

    async def run(self, ctx: AnalysisContext) -> None:
        """One LLM pass over the availability sections + regex candidates; applies the verdicts."""
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        sections = await _availability_inputs(session, ctx.paper_id)
        candidates = await _regex_candidates(session, ctx.paper_id)
        if not sections and not candidates:
            return  # nothing to extract: no LLM call
        template = await _active_template(session, LlmTask.EXTRACT_ARTIFACTS)
        version = prompt_version(LlmTask.EXTRACT_ARTIFACTS, template)
        messages = render_prompt(
            template,
            title=paper.title or "(untitled)",
            availability_sections=sections,
            regex_hits=[
                {
                    "reference": reference,
                    "match_type": _match_type(reference),
                }
                for candidate in candidates
                for reference in [_reference_of(candidate)]
            ],
        )
        result = await ctx.llm.complete_structured(
            task=LlmTask.EXTRACT_ARTIFACTS,
            messages=messages,
            output_model=ExtractArtifactsOutput,
            prompt_version=version,
            paper_id=ctx.paper_id,
        )
        await self._apply(session, ctx.paper_id, result.output, candidates)

    async def _apply(
        self,
        session: AsyncSession,
        paper_id: UUID,
        output: ExtractArtifactsOutput,
        candidates: list[Artifact],
    ) -> None:
        """Apply the LLM verdicts (see module docstring for the write semantics)."""
        # Candidates by every string a verdict may echo (url, label, reference, resolved link).
        candidate_by_ref: dict[str, Artifact] = {}
        for candidate in candidates:
            reference = _reference_of(candidate)
            for key in (reference, candidate.url, candidate.label, resolver_url(reference)):
                if key:
                    candidate_by_ref.setdefault(key, candidate)
        # All existing artifacts of the paper by dedupe key, for the (paper_id, url) dedup.
        existing = (
            (
                await session.execute(
                    select(Artifact)
                    .where(Artifact.paper_id == paper_id)
                    .order_by(Artifact.created_at, Artifact.id)
                )
            )
            .scalars()
            .all()
        )
        by_key = {_dedupe_key(row.url, row.label): row for row in existing}

        for verdict in output.artifacts:
            # The reference string (URL, DOI or accession) becomes a usable link in ``url``
            # (resolver URL for DOIs/accessions, the URL itself otherwise); the raw identifier
            # is kept in ``label`` whenever the link is not the reference itself.
            reference = verdict.reference
            url = resolver_url(reference) or reference
            target = candidate_by_ref.get(reference) or by_key.get(url) or by_key.get(reference)
            if verdict.kind is LlmArtifactKind.IRRELEVANT:
                # Delete the regex candidate; human/upload/other rows are never touched.
                if target is not None and target.source is SourceName.REGEX_EXTRACTED:
                    await session.delete(target)
                    by_key.pop(_dedupe_key(target.url, target.label), None)
                    candidate_by_ref.pop(reference, None)
                continue
            kind = ArtifactKind(verdict.kind.value)
            base_label = (
                verdict.label or (target.label if target is not None else None) or reference
            )
            if url != reference and reference not in base_label:
                label = f"{base_label} ({reference})"
            else:
                label = base_label
            if target is None:
                new_row = Artifact(
                    paper_id=paper_id,
                    kind=kind,
                    url=url,
                    label=label,
                    source=SourceName.LLM_EXTRACTED,
                )
                session.add(new_row)
                # Track the row written in this loop, so a duplicate verdict echoing the same
                # reference updates it instead of inserting a second row.
                by_key[_dedupe_key(url, label)] = new_row
                candidate_by_ref[reference] = new_row
                continue
            if target.source in (SourceName.HUMAN, SourceName.UPLOAD):
                continue  # never touch human/upload artifacts (and do not duplicate them)
            # A regex candidate becomes its verdict row; an existing llm_extracted row is updated
            # in place — one artifact per (paper_id, url).
            old_key = _dedupe_key(target.url, target.label)
            target.kind = kind
            target.label = label
            target.url = url
            target.source = SourceName.LLM_EXTRACTED
            new_key = _dedupe_key(target.url, target.label)
            if new_key != old_key:
                by_key.pop(old_key, None)
            by_key[new_key] = target
            candidate_by_ref[reference] = target
        await session.flush()
