"""Unit tests for web-reference classification (``paperz.references.web.is_web_reference``).

A raw reference whose link is on a non-scholarly host and is not a PDF (blog posts, GitHub,
Hugging Face, press, docs) is a **web reference**: never title-searched. Scholarly hosts are the
registrable domains in :data:`~paperz.references.web.SCHOLARLY_HOSTS` (subdomains match); a PDF on
any host is never a web reference. A reference without a URL is never a web reference.
"""

import pytest

from paperz.references.web import SCHOLARLY_HOSTS, is_web_reference


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/example-org/paperz-mock-refs",
        "http://github.com/example-org/repo",
        "https://www.github.com/example-org/repo",
        "https://huggingface.co/example-org/model",
        "https://huggingface.co/datasets/example-org/data",
        "https://openai.com/research/some-post",
        "https://www.anthropic.com/news/some-news",
        "https://blog.google/technology/ai/some-post/",
        "https://news.example.org/some-article",
        "https://example.org/blog/post",
        "https://mariozechner.at/blog/2026/some-post",
        "https://www.tensorflow.org/guide/some-page",
        "https://docs.github.com/en/some-page",
        "https://cloud.google.com/blog/products/ai/some-post",
        "https://alignmentforum.org/posts/some-post",
        "https://www.youtube.com/watch?v=abc",
        "https://x.com/someone/status/123",
        "https://kaggle.com/datasets/example-org/data",
    ],
)
def test_web_reference(url: str) -> None:
    assert is_web_reference(url) is True


@pytest.mark.parametrize(
    "url",
    [
        # every family of scholarly host (subdomains and www. match)
        "https://arxiv.org/abs/2101.00001",
        "https://export.arxiv.org/pdf/2101.00001.pdf",
        "https://biorxiv.org/content/10.1101/2020.05.01.123456v2",
        "https://www.medrxiv.org/content/10.1101/x",
        "https://doi.org/10.1038/nature12373",
        "http://dx.doi.org/10.1109/CVPR.2017.121",
        "https://www.crossref.org/whatever",
        "https://openreview.net/forum?id=abc123",
        "https://aclanthology.org/2021.acl-long.1/",
        "http://www.aclweb.org/anthology/P18-1001/",
        "https://proceedings.mlr.press/v97/smith20a.html",
        "https://papers.nips.cc/paper/2017/hash/abc",
        "https://proceedings.neurips.cc/paper/2020/hash/abc",
        "https://ojs.aaai.org/index.php/AAAI/article/view/123",
        "https://www.ijcai.org/proceedings/2020/123",
        "https://openaccess.thecvf.com/content/CVPR2021/html/x_CVPR_2021_paper.html",
        "https://www.thecvf.com/content/whatever",
        "https://www.usenix.org/conference/osdi20/presentation/x",
        "https://dl.acm.org/doi/10.1145/3442188.3445922",
        "https://ieeexplore.ieee.org/document/123456",
        "https://link.springer.com/article/10.1007/s00146-020-00999-5",
        "https://www.sciencedirect.com/science/article/pii/S0092867420301056",
        "https://linkinghub.elsevier.com/retrieve/pii/S0092867420301056",
        "https://www.nature.com/articles/s41586-020-2797-9",
        "https://npg.nature.com/articles/x",
        "https://www.science.org/doi/10.1126/science.abc",
        "https://www.cell.com/cell/fulltext/S0092-8674(20)30105-6",
        "https://www.pnas.org/doi/10.1073/pnas.1234567",
        "https://onlinelibrary.wiley.com/doi/10.1002/anie.202000123",
        "https://journals.plos.org/plosone/article?id=10.1371/x",
        "https://www.frontiersin.org/articles/10.3389/x",
        "https://www.mdpi.com/2072-4292/12/1/123",
        "https://elifesciences.org/articles/12345",
        "https://www.annualreviews.org/doi/10.1146/annurev-x",
        "https://pubmed.ncbi.nlm.nih.gov/12345678/",
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC4221872/",
        "https://www.ebi.ac.uk/europepmc/articles/PMC4221872",
        "https://www.semanticscholar.org/paper/abc",
        "https://api.semanticscholar.org/graph/v1/paper/x",
        "https://papers.ssrn.com/sol3/papers.cfm?abstract_id=123",
        "https://www.jstor.org/stable/123456",
        "https://academic.oup.com/journal/article/123",
        "https://direct.mit.edu/books/book/123",
        "https://zenodo.org/records/123456",
        "https://osf.io/abc123/",
        "https://dblp.org/rec/conf/x/y",
        "https://dblp.uni-trier.de/rec/x",
        "https://www.cureus.com/articles/12345",
        # proceedings and repositories found as "web" on live data before they were listed
        "https://proceedings.iclr.cc/paper_files/paper/2024/hash/abc-Abstract-Conference.html",
        "https://mlanthology.org/iclr/2024/someone2024title/",
        "https://hdl.handle.net/1721.1/12345",
        "https://saemobilus.sae.org/content/2020-01-0001",
        "https://jmlr.org/papers/v21/20-074.html",
        "https://journals.aps.org/pre/abstract/10.1103/PhysRevE.50.3171",
        "https://www.tandfonline.com/doi/full/10.1080/x",
        # uppercase host and www.
        "HTTPS://WWW.OPENREVIEW.NET/FORUM?ID=ABC",
        # a PDF on any host is a document, not a web page
        "https://cs.stanford.edu/~someone/paper.pdf",
        "https://example.org/blog/post.pdf",
        "https://github.com/example-org/repo/releases/download/v1/paper.PDF",
        # a scholarly PDF
        "https://arxiv.org/pdf/2101.00001.pdf",
        "https://www.nature.com/articles/s41586-020-2797-9.pdf",
        # no URL at all
        None,
        "",
    ],
)
def test_not_a_web_reference(url: str | None) -> None:
    assert is_web_reference(url) is False


def test_scholarly_hosts_are_registrable_domains() -> None:
    # The list holds registrable domains, never paths or ports.
    for domain in SCHOLARLY_HOSTS:
        assert "/" not in domain and ":" not in domain
        assert domain == domain.lower()
    assert "arxiv.org" in SCHOLARLY_HOSTS and "doi.org" in SCHOLARLY_HOSTS


def test_non_http_url_is_not_web() -> None:
    assert is_web_reference("ftp://example.org/x") is False
    assert is_web_reference("not a url") is False
