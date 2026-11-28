"""Tests for ``paperz.parsing.sections`` heading heuristics (T15)."""

import pytest

from paperz.contracts.domain import SectionKind
from paperz.parsing.sections import classify_heading, is_fragment_head, parse_number, strip_number


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("Abstract", SectionKind.ABSTRACT),
        ("ABSTRACT", SectionKind.ABSTRACT),
        ("1. Introduction", SectionKind.INTRO),
        ("Introduction", SectionKind.INTRO),
        ("2 Related Work", SectionKind.INTRO),
        ("Background", SectionKind.INTRO),
        ("Prior Work and Literature", SectionKind.INTRO),
        ("Preliminaries", SectionKind.INTRO),
        ("Overview", SectionKind.INTRO),
        ("Motivation", SectionKind.INTRO),
        ("Methods", SectionKind.METHODS),
        ("2.1 Methods", SectionKind.METHODS),
        ("MATERIALS AND METHODS", SectionKind.METHODS),
        ("Materials & Methods", SectionKind.METHODS),
        ("Experimental Setup", SectionKind.METHODS),
        ("Experimental Procedures", SectionKind.METHODS),
        ("Study Design", SectionKind.METHODS),
        ("Data Collection", SectionKind.METHODS),
        ("Datasets", SectionKind.METHODS),
        ("Participants and Methods", SectionKind.METHODS),
        ("Proposed Approach", SectionKind.METHODS),
        ("Model Architecture", SectionKind.METHODS),
        ("Pre-training BERT", SectionKind.METHODS),
        ("Fine-tuning", SectionKind.METHODS),
        ("Statistical Analysis", SectionKind.METHODS),
        ("Implementation Details", SectionKind.METHODS),
        ("Results", SectionKind.RESULTS),
        ("3. Results and Discussion", SectionKind.RESULTS),
        ("Experiments", SectionKind.RESULTS),
        ("Experimental Results", SectionKind.RESULTS),
        ("Evaluation", SectionKind.RESULTS),
        ("Ablation Studies", SectionKind.RESULTS),
        ("Findings", SectionKind.RESULTS),
        ("Benchmark Performance", SectionKind.RESULTS),
        ("Case Studies", SectionKind.RESULTS),
        ("Discussion", SectionKind.DISCUSSION),
        ("General Discussion", SectionKind.DISCUSSION),
        # A combined heading is primarily discussion, not conclusion.
        ("Discussion and Conclusions", SectionKind.DISCUSSION),
        ("Conclusion", SectionKind.CONCLUSION),
        ("Conclusions", SectionKind.CONCLUSION),
        ("Concluding Remarks", SectionKind.CONCLUSION),
        ("Summary and Conclusion", SectionKind.CONCLUSION),
        ("Data Availability", SectionKind.DATA_AVAILABILITY),
        ("Data Availability Statement", SectionKind.DATA_AVAILABILITY),
        ("Availability of Supporting Data", SectionKind.DATA_AVAILABILITY),
        ("Data and Code Availability", SectionKind.DATA_AVAILABILITY),
        ("Code Availability", SectionKind.CODE_AVAILABILITY),
        ("Software Availability", SectionKind.CODE_AVAILABILITY),
        ("Availability of Source Code", SectionKind.CODE_AVAILABILITY),
        # No dedicated kind: falls through to other.
        ("Acknowledgements", SectionKind.OTHER),
        ("References", SectionKind.OTHER),
        ("Appendix", SectionKind.OTHER),
        ("Reproducibility", SectionKind.OTHER),
        ("3 BERT", SectionKind.OTHER),
        ("LTR & No NSP:", SectionKind.OTHER),
        ("SQuAD v1.1", SectionKind.OTHER),
        ("", SectionKind.OTHER),
        (None, SectionKind.OTHER),
    ],
)
def test_classify_heading(heading: str | None, expected: SectionKind) -> None:
    assert classify_heading(heading) == expected


@pytest.mark.parametrize(
    ("heading", "number"),
    [
        ("2.1 Methods", "2.1"),
        ("3. Methods", "3"),
        ("A. Introduction", "A"),
        ("IV. Results", "IV"),
        ("A.2 Pre-training Procedure", "A.2"),
        ("Introduction", None),
        ("LTR & No NSP:", None),
        ("", None),
    ],
)
def test_parse_number(heading: str, number: str | None) -> None:
    assert parse_number(heading) == number


def test_strip_number() -> None:
    assert strip_number("2.1 Methods") == "Methods"
    assert strip_number("Introduction") == "Introduction"
    assert strip_number("3.") == "3."  # no space after the number: not a numbering prefix


@pytest.mark.parametrize(
    ("heading", "number", "expected"),
    [
        # Real heads from the recorded fixtures.
        ("Introduction", None, False),
        ("Materials and Methods", None, False),
        ("Data availability.", None, False),
        ("Statistical analysis.", None, False),
        ("Ms4a3 is specifically expressed by monocyte-committed progenitors", None, False),
        ("LTR & No NSP:", None, False),
        ("2.1 Methods", "2.1", False),  # numbered: always real
        ("1 Introduction", "1", False),
        # Sentence fragments and captions GROBID promotes to heads in real output.
        ("for gating strategy).", None, True),  # lowercase start + ")."
        ("M", None, True),  # single letter (Nature Comms)
        ("(", None, True),
        ("2 .", None, True),  # number-only head
        ("Figure 1 .", None, True),
        ("Figure 1 |", None, True),
        ("FIGURE 1: Changes in chest X-ray images", None, True),
        ("ScaledFigure 2 :", None, True),  # mangled caption
        ("Figure S1 (", None, True),
        ("Table 2 :", None, True),
        ("", None, True),
    ],
)
def test_is_fragment_head(heading: str, number: str | None, expected: bool) -> None:
    assert is_fragment_head(heading, number) == expected
