"""Pure unit tests for the PR "resolve unresolved references" helpers:
``paperz.pipeline.reference_resolution`` (the junk-title heuristic, raw-reference parsing, the
confident-match rule) and ``paperz.pipeline.references``' canonical title forms. No DB, no
network.
"""

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.pipeline.reference_resolution import (
    RawReferenceFields,
    is_confident_match,
    is_plausible_reference_title,
    parse_raw_reference,
)
from paperz.pipeline.references import canonical_title, title_similarity, titles_equivalent

# --- junk filter: the BERT S2 fragments must be rejected ---------------------------------------

BERT_JUNK_TITLES = [
    "We provide examples of the pre-training tasks in the following",
    "2016) rather than the standard relu, following OpenAI GPT. "
    "The training loss is the sum of the mean masked LM likelihood",
]

REAL_TITLES = [
    "Improving language understanding with unsupervised learning",  # GPT, no id from S2
    "Corpus of linguistic acceptability",  # CoLA, no id from S2
    "Distributed representations of words and phrases and their compositionality",
    "Attention is all you need",
    "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
    "3D convolutional neural networks for speech",  # digit-start, but the token has a letter
    "Graph neural networks for molecular property prediction models",
]


def test_bert_s2_fragments_are_implausible() -> None:
    for title in BERT_JUNK_TITLES:
        assert not is_plausible_reference_title(title), title


def test_real_titles_are_plausible() -> None:
    for title in REAL_TITLES:
        assert is_plausible_reference_title(title), title


def test_implausible_shapes() -> None:
    # each of these trips >= 2 independent junk signals (MIN_JUNK_SIGNALS)
    assert not is_plausible_reference_title(None)
    assert not is_plausible_reference_title("")
    assert not is_plausible_reference_title("   ")
    assert not is_plausible_reference_title("we show that it works")  # lowercase start + "we"
    assert not is_plausible_reference_title("(see section 3)")  # bracket start + "see section"
    assert not is_plausible_reference_title("[12] see table 2 for details")  # bracket + markers
    assert not is_plausible_reference_title(
        "1234) see table 2, as shown in fig. 3"
    )  # digit start + markers
    assert not is_plausible_reference_title(
        "Our model is described in the appendix"
    )  # our + appendix
    assert not is_plausible_reference_title(
        "The following section summarizes our results"
    )  # two markers
    assert not is_plausible_reference_title("See Table 2 for details")  # "see table" + "table 2"
    assert not is_plausible_reference_title("As shown in Fig. 3, ...")  # markers + "..."
    assert not is_plausible_reference_title("A study of X, as discussed in Section 4")  # 2 markers
    assert not is_plausible_reference_title("x" * 400)  # too long
    assert not is_plausible_reference_title(" ".join(["word"] * 40))  # too many words


def test_single_junk_signal_keeps_real_titles() -> None:
    # One signal alone can occur in a real title — the >= 2 signals rule keeps these:
    assert is_plausible_reference_title(
        "Do we need hundreds of classifiers to solve real world problems"
    )
    assert is_plausible_reference_title("The following section summarizes")  # only "the following"
    assert is_plausible_reference_title("A study of X, and")  # only the trailing stopword
    assert is_plausible_reference_title("[12] some result")  # only the bracket start


# --- raw reference parsing -----------------------------------------------------------------------


def test_parse_raw_reference_synthesized_shape() -> None:
    fields = parse_raw_reference(
        "Alex Warstadt, Shijie Wu. Corpus of linguistic acceptability. (2018). arXiv"
    )
    assert fields.title == "Corpus of linguistic acceptability"
    assert fields.year == 2018
    assert fields.first_author == "Alex Warstadt"
    assert fields.surname == "warstadt"


def test_parse_raw_reference_initials_shape() -> None:
    fields = parse_raw_reference("Doe, J. Mystery title. Venue 1:1, 2019.")
    assert fields.title == "Mystery title"
    assert fields.year == 2019
    assert fields.surname == "doe"


def test_parse_raw_reference_long_author_list() -> None:
    fields = parse_raw_reference(
        "Tomas Mikolov, Kai Chen, Greg Corrado, Jeffrey Dean. "
        "Distributed representations of words and phrases and their compositionality. NIPS, 2013."
    )
    assert fields.title == (
        "Distributed representations of words and phrases and their compositionality"
    )
    assert fields.year == 2013
    assert fields.first_author == "Tomas Mikolov"


def test_parse_raw_reference_no_title() -> None:
    # The live BERT case: a GROBID reference with authors and a year but no title at all.
    # T42: the author list is not the title, but its first name is kept as the first author.
    fields = parse_raw_reference("Z Chen, H Zhang, X Zhang, L Zhao. (2018)")
    assert fields.title is None
    assert fields.year == 2018
    assert fields.first_author == "Z Chen"
    assert fields.surname == "chen"


def test_parse_raw_reference_empty() -> None:
    assert parse_raw_reference("") == RawReferenceFields()
    assert parse_raw_reference("   ") == RawReferenceFields()


# --- canonical titles ----------------------------------------------------------------------------


def test_canonical_title_normalizes_punctuation_ampersand_and_case() -> None:
    assert (
        canonical_title("Distributed Representations of Words & Phrases!")
        == "distributed representations of words and phrases"
    )
    assert canonical_title("BERT: Pre-training...") == "bert pre training"
    assert canonical_title("  Attention   Is All You Need. ") == "attention is all you need"


def test_titles_equivalent_allows_only_essentially_the_same_title() -> None:
    attn = "Attention is all you need"
    # exact / punctuation / case / "&" slack
    assert titles_equivalent(attn, "Attention Is All You Need!")
    assert titles_equivalent(
        "Distributed Representations of Words & Phrases",
        "distributed representations of words and phrases",
    )
    # subtitle truncation before ':' / ' - ' is the same work
    assert titles_equivalent(attn, attn + ": the transformer")
    assert titles_equivalent(attn + ": the transformer", attn)
    # small OCR/typo differences (canonical similarity >= 0.9)
    assert titles_equivalent(attn, "Attention is all you ned")
    assert title_similarity(canonical_title(attn), canonical_title(attn + " in French")) >= 0.75
    # strict supersets are DIFFERENT works, at any similarity
    assert not titles_equivalent(attn, attn + " in French")
    assert not titles_equivalent(attn + " in French", attn)
    assert not titles_equivalent(attn, attn + " (v2)")
    assert not titles_equivalent(
        "Deep residual learning for image recognition",
        "Deep residual learning for image recognition in French",  # sim is exactly 0.9
    )
    assert not titles_equivalent(
        "Distributed representations of words and phrases",
        "Distributed representations of words and phrases and their compositionality",
    )
    # response/version subtitles denote a different work
    assert not titles_equivalent(attn, attn + ": a reply")
    assert not titles_equivalent(attn, attn + " - revisited")
    # anagrams are different titles
    assert not titles_equivalent("Effects of A on B", "Effects of B on A")


# --- confident match -----------------------------------------------------------------------------


def _candidate(
    title: str,
    year: int | None,
    first_author: str | None,
    *,
    doi: str = "10.9999/cand",
) -> SourcePaper:
    return SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=doi),
        title=title,
        year=year,
        authors=[SourceAuthor(name=first_author)] if first_author else [],
    )


def test_confident_match_accepts_title_year_author() -> None:
    fields = RawReferenceFields(
        title="Corpus of linguistic acceptability", year=2018, first_author="Alex Warstadt"
    )
    assert is_confident_match(
        _candidate("Corpus of Linguistic Acceptability", 2019, "Alex Warstadt"), fields
    )
    # year within ±1 on either side, preprint vs published
    assert is_confident_match(
        _candidate("Corpus of Linguistic Acceptability", 2017, "A. Warstadt"), fields
    )


def test_confident_match_rejects_wrong_year() -> None:
    fields = RawReferenceFields(title="Some study", year=2018, first_author="Alex Warstadt")
    assert not is_confident_match(_candidate("Some study", 2015, "Alex Warstadt"), fields)


def test_confident_match_rejects_different_first_author() -> None:
    fields = RawReferenceFields(title="Some study", year=2018, first_author="Alex Warstadt")
    assert not is_confident_match(_candidate("Some study", 2018, "Bob Other"), fields)


def test_confident_match_rejects_similar_but_different_title() -> None:
    fields = RawReferenceFields(
        title="Corpus of linguistic acceptability", year=2018, first_author="Alex Warstadt"
    )
    # Similar but a different paper (0.88 similarity, 4-word containment): not confident.
    assert not is_confident_match(
        _candidate("Corpus of linguistic acceptability in French", 2018, "Alex Warstadt"), fields
    )
    assert not is_confident_match(
        _candidate("A different paper entirely", 2018, "Alex Warstadt"), fields
    )


def test_confident_match_accepts_subtitle_truncation() -> None:
    fields = RawReferenceFields(
        title="Attention is all you need", year=2017, first_author="Ashish Vaswani"
    )
    # A candidate whose title adds a subtitle after ':' is the same work (subtitle truncation).
    assert is_confident_match(
        _candidate("Attention is all you need: the transformer", 2017, "Ashish Vaswani"), fields
    )


def test_confident_match_rejects_superset_title_same_author() -> None:
    fields = RawReferenceFields(
        title="Attention is all you need", year=2017, first_author="Ashish Vaswani"
    )
    # Near-duplicate superset titles are different works even with the same first author and
    # year within ±1.
    assert not is_confident_match(
        _candidate("Attention is all you need in French", 2018, "Ashish Vaswani"), fields
    )
    assert not is_confident_match(
        _candidate("Attention is all you need (v2)", 2017, "Ashish Vaswani"), fields
    )
    assert not is_confident_match(
        _candidate("Attention is all you need: a reply", 2017, "Ashish Vaswani"), fields
    )


def test_confident_match_same_author_specific_title_tolerates_a_wrong_year() -> None:
    # BERT's reference string dates Mikolov et al. (NIPS 2013) to 2009.
    fields = RawReferenceFields(
        title="Distributed representations of words and phrases and their compositionality",
        year=2009,
        first_author="Tomas Mikolov",
    )
    candidate = _candidate(
        "Distributed Representations of Words and Phrases and their Compositionality",
        2013,
        "Tomas Mikolov",
    )
    assert is_confident_match(candidate, fields)
    # Without the author corroboration the strict ±1 rule applies.
    no_author = RawReferenceFields(title=fields.title, year=2009, first_author=None)
    assert not is_confident_match(candidate, no_author)
    # Beyond the widened window: rejected.
    far = RawReferenceFields(title=fields.title, year=2003, first_author="Tomas Mikolov")
    assert not is_confident_match(candidate, far)


def test_confident_match_exact_long_title_tolerates_a_mangled_first_author() -> None:
    # GROBID read "Lisa Anne Hendricks, Oliver Wang, ..." as "Anne Lisa, Oliver Hendricks, ...".
    title = "Localizing moments in video with natural language"
    fields = RawReferenceFields(title=title, year=2017, first_author="Anne Lisa")
    candidate = _candidate(
        "Localizing Moments in Video with Natural Language", 2017, "L. Hendricks"
    )
    assert is_confident_match(candidate, fields)
    # ... but only with agreeing, known years,
    assert not is_confident_match(
        candidate, RawReferenceFields(title=title, year=2012, first_author="Anne Lisa")
    )
    assert not is_confident_match(
        candidate, RawReferenceFields(title=title, year=None, first_author="Anne Lisa")
    )
    # ... an exact title (no near-duplicate slack),
    near = _candidate("Localizing moments in video with natural language queries", 2017, "X Y")
    assert not is_confident_match(near, fields)
    # ... and a long enough title: short titles still need the author.
    short = RawReferenceFields(title="Cats and dogs", year=2012, first_author="M Omkar")
    assert not is_confident_match(_candidate("Cats and Dogs", 2012, "O. Parkhi"), short)


def test_parse_raw_reference_never_picks_the_venue_as_the_title() -> None:
    fields = parse_raw_reference(
        "Dan Hendrycks, Kevin Zhao, Steven Basart, Jacob Steinhardt, Dawn Song. Natural "
        "adversarial examples. (2021). Conference on Computer Vision and Pattern Recognition "
        "(CVPR)"
    )
    assert fields.title == "Natural adversarial examples"
    assert fields.year == 2021
    fields = parse_raw_reference(
        "Hu Xu, Saining Xie. Demystifying CLIP data. Transactions on Machine Learning Research"
    )
    assert fields.title == "Demystifying CLIP data"
