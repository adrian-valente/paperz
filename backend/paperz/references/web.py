"""Web-reference classification (a raw reference whose link is a non-scholarly web page).

A raw citation whose link points at a blog post, a GitHub/Hugging Face repository, a press or
docs page is a legitimate reference, but never a paper: it must not be title-searched. Such a
reference is a **web reference**: shown with its title as written, its domain and an Open link.

:func:`is_web_reference` is True exactly when the URL's host is **not** one of the scholarly
hosts in :data:`SCHOLARLY_HOSTS` (registrable domains; subdomains match) and the path does not end
in ``.pdf`` — a PDF on any host is a document, not a web page, and is never classified as web. A
reference without a URL is never a web reference.
"""

from urllib.parse import urlsplit

__all__ = ["SCHOLARLY_HOSTS", "is_web_reference"]

#: Registrable domains whose pages are scholarly content (papers, proceedings, preprints,
#: bibliographies, catalogue records). Subdomains match (``dl.acm.org`` matches ``acm.org``).
#: Preprint servers, proceedings, publishers, indexes and repositories — not blogs, code or
#: model hubs, which are web references.
SCHOLARLY_HOSTS: frozenset[str] = frozenset(
    {
        # preprint servers and overlay journals
        "arxiv.org",
        "biorxiv.org",
        "medrxiv.org",
        # DOI resolvers and metadata agencies
        "doi.org",
        "crossref.org",
        "datacite.org",
        "unpaywall.org",
        # review and proceedings venues
        "openreview.net",  # ICLR & friends
        "aclanthology.org",  # ACL Anthology
        "aclweb.org",  # the anthology's legacy host
        "mlr.press",  # PMLR (proceedings.mlr.press)
        "neurips.cc",  # proceedings.neurips.cc, datasets-benchmarks-proceedings.neurips.cc
        "nips.cc",  # papers.nips.cc
        "aaai.org",  # ojs.aaai.org
        "ijcai.org",
        "thecvf.com",  # openaccess.thecvf.com — CVF
        "usenix.org",
        "iclr.cc",  # proceedings.iclr.cc
        "icml.cc",
        "mlanthology.org",  # the ML Anthology (proceedings index)
        "jmlr.org",
        "mlsys.org",  # proceedings.mlsys.org
        "ecva.net",  # ECCV
        "isca-speech.org",
        "isca-archive.org",  # Interspeech
        "bmva.org",
        "ceur-ws.org",
        "vldb.org",  # PVLDB
        "kdd.org",
        "sae.org",  # SAE technical papers (saemobilus.sae.org)
        # publishers
        "acm.org",  # dl.acm.org
        "ieee.org",  # ieeexplore.ieee.org
        "springer.com",  # link.springer.com
        "sciencedirect.com",  # Elsevier
        "elsevier.com",  # linkinghub.elsevier.com, *.elsevier.com
        "nature.com",
        "science.org",
        "cell.com",
        "pnas.org",
        "wiley.com",  # onlinelibrary.wiley.com
        "plos.org",  # journals.plos.org
        "frontiersin.org",
        "mdpi.com",
        "elifesciences.org",
        "annualreviews.org",
        "oup.com",  # academic.oup.com
        "direct.mit.edu",  # MIT Press
        "cureus.com",
        "tandfonline.com",
        "sagepub.com",
        "cambridge.org",
        "aps.org",  # journals.aps.org (Physical Review)
        "iop.org",
        "aip.org",
        "acs.org",
        "rsc.org",
        "royalsocietypublishing.org",
        "physiology.org",
        "jneurosci.org",
        "biomedcentral.com",
        "peerj.com",
        "jamanetwork.com",
        "nejm.org",
        "thelancet.com",
        "bmj.com",
        "karger.com",
        "degruyter.com",
        "worldscientific.com",
        "ams.org",
        "siam.org",
        "projecteuclid.org",
        "informs.org",
        # indexes, repositories, catalogues
        "semanticscholar.org",
        "dblp.org",
        "uni-trier.de",  # dblp.uni-trier.de
        "ssrn.com",
        "jstor.org",
        "zenodo.org",
        "osf.io",
        "handle.net",  # hdl.handle.net (theses, reports)
        "researchgate.net",
        "hal.science",
        "archives-ouvertes.fr",  # hal.archives-ouvertes.fr
        "europepmc.org",
        # biomedical
        "nih.gov",  # pubmed.ncbi.nlm.nih.gov, pmc.ncbi.nlm.nih.gov
        "ebi.ac.uk",  # Europe PMC (www.ebi.ac.uk)
    }
)


def is_web_reference(raw_url: str | None) -> bool:
    """Whether the raw reference's link (``raw_url``) is a **web reference**: an http(s) page on a
    non-scholarly host that is not a PDF — see the module docstring. ``None`` (no URL) and
    non-http(s) URLs are never web references. Host matching is case-insensitive and covers
    subdomains and ``www.``."""
    if not raw_url:
        return False
    try:
        parts = urlsplit(raw_url)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    path = (parts.path or "").rstrip("/")
    if path.lower().endswith(".pdf"):
        return False
    return not any(host == domain or host.endswith("." + domain) for domain in SCHOLARLY_HOSTS)
