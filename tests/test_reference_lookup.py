"""Offline tests for the reference-lookup server: every HTTP call is replaced by a fake."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1] / "servers" / "reference_lookup" / "server.py"
spec = importlib.util.spec_from_file_location("reference_lookup", SERVER)
rl = importlib.util.module_from_spec(spec)
sys.modules["reference_lookup"] = rl
spec.loader.exec_module(rl)


def work(wid, title, year, authors, doi=None, cited=5, refs=()):
    return {
        "id": f"https://openalex.org/{wid}",
        "title": title,
        "publication_year": year,
        "cited_by_count": cited,
        "doi": f"https://doi.org/{doi}" if doi else None,
        "authorships": [{"author": {"display_name": a}} for a in authors],
        "primary_location": {"landing_page_url": f"https://x/{wid}", "source": {"display_name": "J"}},
        "referenced_works": [f"https://openalex.org/{r}" for r in refs],
    }


def cr(title, year, authors, doi, cited=5):
    """One Crossref item."""
    return {
        "DOI": doi, "title": [title], "issued": {"date-parts": [[year, 1, 1]]}, "type": "journal-article",
        "author": [{"given": a.rsplit(" ", 1)[0], "family": a.rsplit(" ", 1)[-1]} for a in authors],
        "container-title": ["J"], "is-referenced-by-count": cited, "URL": f"https://doi.org/{doi}",
    }


def crossref(*items):
    return json.dumps({"status": "ok", "message": {"items": list(items)}})


ATOM_ATTENTION = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/1706.03762v7</id><published>2017-06-12T10:00:00Z</published>
<title>Attention Is All You Need</title>
<author><name>Ashish Vaswani</name></author><author><name>Noam Shazeer</name></author></entry></feed>"""

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2007.11898v2</id><published>2020-07-23T10:00:00Z</published>
<title>ORB-SLAM3: An Accurate Open-Source Library for Visual, Visual-Inertial and Multi-Map SLAM</title>
<author><name>Carlos Campos</name></author><author><name>Richard Elvira</name></author></entry></feed>"""


def oaire(*items, total=None):
    """An OpenAIRE Graph answer: items are (title, year, [authors], doi-or-None)."""
    results = [{"type": "publication", "mainTitle": t, "publicationDate": f"{y}-01-01", "authors": [{"fullName": a} for a in au], "pids": [{"scheme": "doi", "value": d}] if d else [], "id": "x::1"} for t, y, au, d in items]
    return json.dumps({"header": {"numFound": len(results) if total is None else total}, "results": results})


def only_openaire(*items, total=None):
    """A fetch where Crossref and arXiv know nothing and OpenAIRE knows these works."""

    def fetch(url, params=None):
        if url == rl.CROSSREF:
            return 200, crossref()
        if url == rl.ARXIV:
            return 200, "<feed xmlns='http://www.w3.org/2005/Atom'></feed>"
        if url == rl.OPENAIRE:
            return 200, oaire(*items, total=total)
        if url == rl.S2_MATCH:
            return 404, ""
        return 404, ""

    return fetch


@pytest.fixture(autouse=True)
def fresh_day(monkeypatch):
    """Every test starts with an empty cache."""
    rl._cache.clear()


@pytest.fixture
def fake(monkeypatch):
    calls = []
    works = {
        "W1": work("W1", "Attention Is All You Need", 2025, ["Ashish Vaswani", "Noam Shazeer"], "10.65215/2q58a426", 26678),
        "W2": work("W2", "Attention Is All You Need", 2017, ["Ashish Vaswani", "Noam Shazeer"], None, 100),
        "W3": work("W3", "Deep Residual Learning for Image Recognition", 2016, ["Kaiming He", "Xiangyu Zhang"], "10.1109/cvpr.2016.90", 200000, refs=["W1", "W2"]),
        "W4": work("W4", "Attention Is All You Need In Speech Separation", 2021, ["Cem Subakan"], None, 600),
    }

    def fetch(url, params=None):
        calls.append((url, params or {}))
        monkeypatch.setattr(rl.time, "sleep", lambda s: None)
        if "doi.org/10.1109/cvpr.2016.90" in url.lower():  # OpenAlex matches DOIs case-insensitively
            return 200, json.dumps(works["W3"])
        if "doi.org/10.9999/dead" in url:
            return 404, ""
        if "10.9999/down" in url:
            return 503, ""
        if url.endswith("/W3"):
            return 200, json.dumps(works["W3"])
        if url == rl.ARXIV:
            if 'ti:"Attention Is All You Need"' == params.get("search_query"):
                return 200, ATOM_ATTENTION
            hit = params.get("id_list") == "2007.11898" or "ORB-SLAM3" in params.get("search_query", "")
            return (200, ATOM) if hit else (200, "<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if url == rl.CROSSREF:  # Crossref has the DOI-registered works: the 2025 reprint, not the 2017 NeurIPS paper
            q = params.get("query.bibliographic", "").lower()
            if "attention" in q:
                return 200, crossref(cr("Attention Is All You Need", 2025, ["Ashish Vaswani", "Noam Shazeer"], "10.65215/2q58a426"), cr("Attention Is All You Need In Speech Separation", 2021, ["Cem Subakan"], "10.1109/icassp.2021.1"))
            if "residual" in q:
                return 200, crossref(cr("Deep Residual Learning for Image Recognition", 2016, ["Kaiming He", "Xiangyu Zhang"], "10.1109/CVPR.2016.90"))
            return 200, crossref()
        if url == rl.OPENAIRE:
            return 200, json.dumps({"header": {"numFound": 0}, "results": []})
        if url.startswith(rl.S2) or url.startswith(rl.CROSSREF + "/"):  # no such title; Crossref has none of the test DOIs
            return 404, ""
        f = params.get("filter", "")
        if f.startswith("openalex:"):
            return 200, json.dumps({"results": [works[i] for i in f.split(":", 1)[1].split("|") if i in works]})
        if f.startswith("cites:"):
            return 200, json.dumps({"results": [works["W4"]]})
        q = params.get("search", "").lower()
        if "attention" in q:
            return 200, json.dumps({"results": [works["W1"], works["W4"], works["W2"]]})
        if "residual" in q:
            return 200, json.dumps({"results": [works["W3"]]})
        return 200, json.dumps({"results": []})

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    return calls


def test_verify_picks_the_agreeing_record_and_explains_mismatches(fake):
    v = rl.verify_reference({"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"], "year": 2017})
    assert v["status"] == "verified" and v["matched_year"] == 2017 and v["notes"] == []  # not the 2025 repost
    assert v["by"] == "arxiv-title" and not any(u == rl.OPENALEX for u, _ in fake)  # found without an OpenAlex search
    v = rl.verify_reference({"title": "Deep Residual Learning for Image Recognition", "authors": ["Yann LeCun"], "year": 2009})
    assert v["status"] == "mismatch" and len(v["problems"]) == 2  # wrong first author, then the year counts too
    assert "LeCun" in v["problems"][0] and "2009" in v["problems"][1]
    v = rl.verify_reference({"title": "Attention Is All You Need", "authors": "Ashish Vaswani and Noam Shazeer", "year": "2025"})
    assert v["status"] == "verified" and v["matched_year"] == 2025
    v = rl.verify_reference({"title": "Telepathic Consensus Among Quantum Drone Swarms", "authors": ["Nobody Real"], "year": 2024})
    assert v["status"] == "not_found" and "title" in v["by"]
    # DOI first; a dead DOI falls back to the title; a failing service is 'unchecked', never 'not found'
    v = rl.verify_reference({"doi": "https://doi.org/10.1109/CVPR.2016.90", "title": "Deep Residual Learning for Image Recognition", "authors": ["Kaiming He"], "year": 2016})
    assert v["status"] == "verified" and v["by"] == "doi" and v["matched_doi"] == "10.1109/cvpr.2016.90"
    v = rl.verify_reference({"doi": "10.9999/dead", "title": "Deep Residual Learning for Image Recognition", "authors": ["Kaiming He"], "year": 2016})
    assert v["status"] == "partial" and v["by"] == "crossref-title" and "unknown to OpenAlex and Crossref" in v["notes"][0]  # a dead DOI is a note, not proof
    v = rl.verify_reference({"doi": "10.9999/down"})
    assert v["status"] == "unchecked" and "HTTP 503" in v["problems"][0]
    v = rl.verify_reference({"arxiv": "arXiv:2007.11898v2", "title": "ORB-SLAM3: An Accurate Open-Source Library for Visual, Visual–Inertial, and Multimap SLAM", "authors": ["Carlos Campos"], "year": 2021})
    assert v["status"] == "verified" and v["by"] == "arxiv"
    assert rl.verify_reference({})["status"] == "unchecked"


def test_bibtex_parsing_and_batch_verdicts(fake):
    bib = """
@inproceedings{vaswani2017attention,
  title = {Attention Is All You Need},
  author = {Vaswani, Ashish and Shazeer, Noam},
  booktitle = {NeurIPS},
  year = {2017}
}
@article{he2016deep, title="Deep Residual Learning for Image Recognition", author="He, Kaiming and Zhang, Xiangyu", journal="CVPR", year=2016, doi={10.1109/CVPR.2016.90}}
@misc{campos2021orbslam3, title={ORB-SLAM3: An Accurate Open-Source Library for Visual, Visual-Inertial and Multi-Map SLAM}, author={Campos, Carlos}, year={2021}, eprint={2007.11898}, archivePrefix={arXiv}}
@article{fake2024, title={Telepathic Consensus Among Quantum Drone Swarms}, author={Real, Nobody}, journal={Nature}, year={2024}}
"""
    refs = rl.parse_bibtex(bib)
    assert [r["citekey"] for r in refs] == ["vaswani2017attention", "he2016deep", "campos2021orbslam3", "fake2024"]
    assert refs[0]["authors"] == ["Vaswani, Ashish", "Shazeer, Noam"] and refs[1]["doi"] == "10.1109/CVPR.2016.90"
    assert refs[2]["arxiv"] == "2007.11898" and refs[3]["venue"] == "Nature"
    out = rl.verify_bibtex(bib)
    assert out["entries"] == 4 and out["counts"] == {"verified": 3, "not_found": 1}
    assert [r["status"] for r in out["results"]] == ["verified", "verified", "verified", "not_found"]


def test_lookup_search_and_neighbours(fake):
    r = rl.lookup_reference("https://doi.org/10.1109/CVPR.2016.90")
    assert r["found"] and r["title"].startswith("Deep Residual") and r["authors"][0] == "Kaiming He" and r["venue"] == "J"
    assert rl.lookup_reference("10.9999/dead") == {"found": False, "ident": "10.9999/dead", "problem": "OpenAlex and Crossref have no such work"}
    a = rl.lookup_reference("2007.11898")
    assert a["found"] and a["venue"] == "arXiv" and a["arxiv"] == "2007.11898v2"
    assert not rl.lookup_reference("hello")["found"]
    s = rl.search_works("attention is all you need", limit=3)
    assert s["source"] == "Crossref" and [x["doi"] for x in s["results"]] == ["10.65215/2q58a426", "10.1109/icassp.2021.1"]
    assert s["results"][0]["authors"][0] == "Ashish Vaswani" and s["results"][0]["year"] == 2025 and s["results"][0]["openalex_id"] is None
    n = rl.citation_neighbours("10.1109/CVPR.2016.90", refs=5, cites=3)
    assert n["paper"]["openalex_id"] == "W3" and [x["openalex_id"] for x in n["references"]] == ["W1", "W2"]
    assert n["cited_by"][0]["openalex_id"] == "W4" and n["cited_by_total"] == 200000


def test_jsonrpc_surface(fake):
    init = rl.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["serverInfo"]["name"] == "reference-lookup" and init["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert rl.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = rl.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in tools] == ["verify_reference", "verify_bibtex", "lookup_reference", "search_works", "citation_neighbours"]
    assert all(t["inputSchema"]["type"] == "object" for t in tools)
    r = rl.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "verify_reference", "arguments": {"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"], "year": 2017}}})
    assert r["result"]["isError"] is False and json.loads(r["result"]["content"][0]["text"])["status"] == "verified"
    bad = rl.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
    assert bad["error"]["code"] == -32602 and "unknown tool" in bad["error"]["message"]
    assert rl.handle({"jsonrpc": "2.0", "id": 5, "method": "resources/list"})["error"]["code"] == -32601
    assert rl.handle({"jsonrpc": "2.0", "id": 6, "method": "ping"})["result"] == {}


def test_helpers():
    assert rl.surname("Vaswani, Ashish") == "vaswani" and rl.surname("Ashish Vaswani") == "vaswani" and rl.surname("") == ""
    assert rl.year_of("2021/22") == 2021 and rl.year_of("n.d.") is None and rl.year_of(1999) == 1999
    assert rl.author_list("A B and C D") == ["A B", "C D"] and rl.author_list(["x", " "]) == ["x"]
    assert rl.title_similarity("Multi-Map SLAM", "Multimap SLAM") >= 0.9 and rl.title_similarity("", "x") == 0.0
    assert rl.parse_arxiv("not xml") == [] and rl.parse_arxiv(ATOM)[0]["arxiv"] == "2007.11898v2"


def test_review_findings_wrong_doi_unicode_robustness(fake, monkeypatch):
    # a DOI that resolves to another paper is a mismatch, even when the title would match by search
    monkeypatch.setattr(rl, "fetch", lambda url, params=None: (200, json.dumps(work("W9", "Soil bacteria of the Negev", 2010, ["A Soil"]))) if "doi.org" in url else only_openaire(("Attention Is All You Need", 2017, ["Ashish Vaswani"], None))(url, params))
    v = rl.verify_reference({"doi": "10.9999/soil", "title": "Attention Is All You Need", "authors": ["Ashish Vaswani"], "year": 2017})
    assert v["status"] == "mismatch" and "points to another paper" in v["problems"][0] and "Soil" in v["problems"][0]
    # accents, LaTeX accents and non-Latin titles
    monkeypatch.setattr(rl, "fetch", only_openaire(("Über Müller: eine Studie", 2019, ["Jürgen Müller"], None)))
    v = rl.verify_reference({"title": r"{\"U}ber M{\"u}ller: eine Studie", "authors": [r"M{\"u}ller, J{\"u}rgen"], "year": 2019})
    assert v["status"] == "verified", v
    assert rl.title_similarity("Uber Muller", "Über Müller") == 1.0
    monkeypatch.setattr(rl, "fetch", only_openaire(("深層学習による自己位置推定", 2020, ["田中 太郎"], None)))
    assert rl.verify_reference({"title": "深層学習による自己位置推定", "authors": ["田中 太郎"], "year": 2020})["status"] == "verified"
    # partial: year off with title and author agreeing; title-only match
    monkeypatch.setattr(rl, "fetch", only_openaire(("Attention Is All You Need", 2017, ["Ashish Vaswani 0001"], None)))
    assert rl.verify_reference({"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"], "year": 2009})["status"] == "partial"
    assert rl.verify_reference({"title": "Attention Is All You Need"})["status"] == "partial"
    # suffixes and 'van der' names
    assert rl.surname("King Jr., Martin Luther") == "king" and rl.surname("Martin Luther King Jr.") == "king" and rl.surname("Ludwig van der Waals") == "waals"
    # DOIs with spaces or reserved characters are encoded, never raise
    assert rl.doi_path("https://doi.org/10.1000/a b#c?d") == "10.1000/ab%23c%3Fd"
    monkeypatch.setattr(rl, "fetch", lambda url, params=None: (0, "boom"))
    assert rl.verify_bibtex("@article{k, title={T}, author={A B}, year={2020}, doi={10.1000/a b}}")["results"][0]["status"] == "unchecked"
    # RPC robustness: non-objects, bad params, unknown tool → errors, never exceptions
    assert rl.handle([1, 2])["error"]["code"] == -32600
    assert rl.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": [1]})["error"]["code"] == -32602
    assert rl.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})["error"]["code"] == -32602
    assert rl.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_works", "arguments": [1]}})["error"]["code"] == -32602
    assert rl.handle({"jsonrpc": "2.0", "id": 4, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})["result"]["protocolVersion"] == rl.PROTOCOL_VERSION
    assert rl.handle(5) ["error"]["code"] == -32600


def test_bibtex_edge_cases(fake):
    bib = r"""
@comment{ @article{ghost, title={Should Not Appear}, author={No One}, year={2000}} }
@preamble{ "\newcommand{\x}{y}" }
@string{nips = "Advances in Neural Information Processing Systems"}
@inproceedings{vaswani2017attention,
  title = {Attention Is {All} You {{Need}}},
  author = {Vaswani, Ashish and Shazeer, Noam},
  booktitle = nips,
  year = 2017
}
@article{he2016deep, title="Deep {Residual} Learning for Image Recognition", author="He, Kaiming", journal="CVPR" # " 2016", year=2016}
@article{he2016deep, title={Duplicate Key}, author={X}, year={2016}}
@misc{nested, title={A {B {C}} and D}, author={Q}, year={2021}}
"""
    refs = rl.parse_bibtex(bib)
    keys = [r["citekey"] for r in refs]
    assert keys == ["vaswani2017attention", "he2016deep", "he2016deep", "nested"]  # the @comment ghost is gone
    assert refs[0]["title"] == "Attention Is All You Need" and refs[0]["venue"] == "Advances in Neural Information Processing Systems"
    assert refs[1]["venue"] == "CVPR 2016" and refs[1]["title"] == "Deep Residual Learning for Image Recognition"
    assert refs[2].get("duplicate_of") == "he2016deep" and refs[3]["title"] == "A B C and D"
    out = rl.verify_bibtex(bib)
    assert any("duplicate citekey" in p for p in out["results"][2]["problems"])
    assert rl.verify_bibtex(bib, limit=2)["skipped"].startswith("2 entries")


def test_arxiv_doi_and_zero_arguments(fake):
    atom = ATOM.replace("</entry>", '<arxiv:doi xmlns:arxiv="http://arxiv.org/schemas/atom">10.1109/TRO.2021.3075644</arxiv:doi></entry>')
    recs = rl.parse_arxiv(atom)
    assert recs[0]["doi"] == "https://doi.org/10.1109/TRO.2021.3075644"
    calls = fake
    rl.call("citation_neighbours", {"ident": "10.1109/CVPR.2016.90", "refs": 0, "cites": 0})
    assert not any("cites:" in (p.get("filter") or "") for _, p in calls)  # cites=0 means no cited-by call


def test_the_original_is_picked_over_a_reprint_in_one_search(monkeypatch):
    """A reprint and the original come back in the same Crossref answer; the year is judged here, with no second search."""
    seen = []

    def fetch(url, params=None):
        seen.append(url)
        return 200, crossref(cr("Attention Is All You Need", 2025, ["Ashish Vaswani"], "10.65215/2q58a426"), cr("Attention Is All You Need", 2017, ["Ashish Vaswani", "Noam Shazeer"], "10.5555/3295222"))

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    v = rl.verify_reference({"title": "Attention Is All You Need", "authors": ["Ashish Vaswani"], "year": 2017})
    assert v["status"] == "verified" and v["matched_year"] == 2017 and v["by"] == "crossref-title" and v["matched_doi"] == "10.5555/3295222"
    assert seen == [rl.CROSSREF]


def test_arxiv_by_title_is_the_last_resort(fake):
    """A paper OpenAlex does not list under its title is still found on arXiv by title."""
    v = rl.verify_reference({"title": "ORB-SLAM3: An Accurate Open-Source Library for Visual, Visual-Inertial and Multi-Map SLAM", "authors": ["Carlos Campos"], "year": 2020})
    assert v["status"] == "verified" and v["by"] == "arxiv-title" and v["matched_year"] == 2020
    assert [c[0] for c in fake] == [rl.CROSSREF, rl.OPENAIRE, rl.ARXIV]  # the fast indexes first, then arXiv; never an OpenAlex search
    assert fake[-1][1]["search_query"].startswith('ti:"ORB-SLAM3')


def test_an_empty_title_search_is_not_found_even_if_arxiv_fails(monkeypatch):
    """OpenAlex answered and had nothing; a later arXiv timeout is a note, not a reason to say unchecked."""

    def fetch(url, params=None):
        if url == rl.ARXIV:
            return 0, "timed out"
        return 200, (crossref() if url == rl.CROSSREF else json.dumps({"results": []}))

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    v = rl.verify_reference({"title": "Fog Is No Obstacle: Perfect Radar Odometry", "year": 2023})
    assert v["status"] == "not_found" and v["notes"] == ["could not also ask arXiv: timed out"]
    monkeypatch.setattr(rl, "fetch", lambda url, params=None: (0, "down"))  # nothing answered at all
    assert rl.verify_reference({"title": "Fog Is No Obstacle"})["status"] == "unchecked"


def test_a_tight_budget_skips_the_arxiv_title_search(monkeypatch):
    seen = []

    def fetch(url, params=None):
        seen.append(url)
        return only_openaire()(url, params)

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    rl.verify_reference({"title": "Nothing Here", "year": 2020}, budget_s=5)
    assert seen == [rl.CROSSREF, rl.OPENAIRE]  # no arXiv title search on a tight budget
    rl.verify_reference({"title": "Nothing Here", "year": 2020})
    assert seen[2:] == [rl.CROSSREF, rl.OPENAIRE, rl.ARXIV]


def test_arxiv_pacing_spreads_concurrent_callers(monkeypatch):
    import threading

    slept = []
    monkeypatch.setattr(rl.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(rl.time, "sleep", lambda s: slept.append(round(s, 2)))
    rl._last_arxiv_call = 0.0
    threads = [threading.Thread(target=rl._pace_arxiv) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(slept) == [3.0, 6.0]  # the first goes now; the next two each wait for their own slot


def _http_error(code, retry_after):
    import email.message
    import urllib.error

    h = email.message.Message()
    if retry_after is not None:
        h["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("https://api.openalex.org/works", code, "x", h, None)


def test_a_long_retry_after_is_reported_at_once_not_waited_out(monkeypatch):
    """OpenAlex under load answers 429 'retry in 39s': the checker says so instead of hanging the chat."""
    tries, slept = [], []

    def urlopen(req, timeout=None):
        tries.append(req.full_url)
        raise _http_error(429, 39)

    monkeypatch.setattr(rl.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(rl.time, "sleep", lambda s: slept.append(s))
    assert rl.fetch(rl.OPENALEX, {"search": "x"}) == (429, "")
    assert len(tries) == 1 and slept == []
    tries.clear()

    def short(req, timeout=None):
        tries.append(req.full_url)
        raise _http_error(503, 1)

    monkeypatch.setattr(rl.urllib.request, "urlopen", short)
    assert rl.fetch(rl.OPENALEX, {"search": "y"}) == (503, "") and len(tries) == 2  # a 1 s pause is retried once


def test_answers_are_cached_and_the_key_never_enters_the_cache(monkeypatch):
    import io

    sent = []

    class Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        sent.append(req.full_url)
        return Resp(b'{"results": []}')

    monkeypatch.setattr(rl.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(rl, "OPENALEX_API_KEY", "k123")
    assert rl.fetch(rl.OPENALEX, {"search": "same"})[0] == 200
    assert rl.fetch(rl.OPENALEX, {"search": "same"})[0] == 200
    assert len(sent) == 1 and "api_key=k123" in sent[0]  # asked once; the key is on the wire
    assert all("k123" not in k for k in rl._cache)  # but not in the cache


def test_not_found_needs_a_broad_index_that_answered_in_full(monkeypatch):
    seen = []
    state = {"openaire": (200, oaire()), "s2": (404, "")}

    def fetch(url, params=None):
        seen.append(url)
        if url == rl.OPENAIRE:
            return state["openaire"]
        if url == rl.S2_MATCH:
            return state["s2"]
        return only_openaire()(url, params)

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    monkeypatch.setattr(rl, "arxiv_wait_s", lambda: 99.0)  # arXiv busy: no title search there
    # OpenAIRE answers with an empty list: that is 'not found', and Semantic Scholar is not asked
    assert rl.verify_reference({"title": "A Made Up Paper"})["status"] == "not_found"
    assert seen == [rl.CROSSREF, rl.OPENAIRE] and not any(u.startswith(rl.OPENALEX) for u in seen)  # never an OpenAlex search
    # OpenAIRE is down and Semantic Scholar is rate-limited: unchecked, never a false 'not found'
    state.update(openaire=(503, ""), s2=(429, ""))
    v = rl.verify_reference({"title": "A Made Up Paper"})
    assert v["status"] == "unchecked" and "OpenAIRE: HTTP 503" in v["problems"] and "Semantic Scholar: HTTP 429" in v["problems"]
    assert "not proof" in v["problems"][-1]  # Crossref had nothing, but Crossref alone cannot say 'not found'
    # OpenAIRE is down, Semantic Scholar says no title is close: not found
    state.update(s2=(404, ""))
    assert rl.verify_reference({"title": "A Made Up Paper"})["status"] == "not_found"
    # OpenAIRE lists more works than one page and none shown is close: its answer alone is not proof
    many = oaire(("Soil bacteria of the Negev", 2010, ["A Soil"], None), total=500)
    state.update(openaire=(200, many), s2=(429, ""))
    assert rl.verify_reference({"title": "A Made Up Paper"})["status"] == "unchecked"
    state.update(s2=(404, ""))
    assert rl.verify_reference({"title": "A Made Up Paper"})["status"] == "not_found"
    # Semantic Scholar finds what the others missed
    state.update(s2=(200, json.dumps({"data": [{"title": "A Made Up Paper", "year": 2019, "authors": [{"name": "Ada Lovelace"}], "externalIds": {"DOI": "10.1/S2"}, "url": "https://www.semanticscholar.org/paper/1"}]})))
    v = rl.verify_reference({"title": "A Made Up Paper", "authors": ["Ada Lovelace"], "year": 2019})
    assert v["status"] == "verified" and v["by"] == "s2-title" and v["matched_doi"] == "10.1/s2"


def test_openaire_records_and_search_fallback(monkeypatch):
    recs, total = rl.parse_openaire(json.dumps({"header": {"numFound": 7}, "results": [
        {"type": "publication", "mainTitle": "A <i>Tagged</i> Title", "publicationDate": "2016-06-01", "authors": [{"fullName": "Jian Sun 0001"}], "pids": [{"scheme": "doi", "value": "10.48550/arXiv.1"}, {"scheme": "doi", "value": "10.1109/X"}], "container": {"name": "CVPR"}, "indicators": {"citationImpact": {"citationCount": 12.0}}},
        {"type": "software", "mainTitle": "a-tagged-title software on GitHub"},
    ]}))
    assert total == 7 and len(recs) == 1 and recs[0]["title"] == "A Tagged Title" and recs[0]["publication_year"] == 2016
    assert recs[0]["authorships"][0]["author"]["display_name"] == "Jian Sun" and recs[0]["doi"] == "https://doi.org/10.1109/x" and recs[0]["cited_by_count"] == 12
    assert rl.parse_openaire("<html>") is None and rl.parse_s2("<html>") is None
    # search_works: Crossref has nothing, OpenAIRE does
    monkeypatch.setattr(rl, "fetch", only_openaire(("A Workshop Paper", 2021, ["Ada Lovelace"], None)))
    s = rl.search_works("workshop paper")
    assert s["source"] == "OpenAIRE" and s["results"][0]["title"] == "A Workshop Paper" and s["results"][0]["year"] == 2021
    monkeypatch.setattr(rl, "fetch", lambda url, params=None: (503, ""))
    assert rl.search_works("anything")["problem"] == "Crossref: HTTP 503; OpenAIRE: HTTP 503"


def test_crossref_records_are_read_and_a_found_paper_needs_one_call(fake):
    recs = rl.parse_crossref(crossref(cr("A <i>Tagged</i> Title", 2020, ["Ada Lovelace"], "10.1/ABC"), {"type": "peer-review", "title": ["Review of X"]}, {"type": "journal-article", "title": []}))
    assert len(recs) == 1 and recs[0]["title"] == "A Tagged Title" and recs[0]["doi"] == "https://doi.org/10.1/abc"
    assert recs[0]["authorships"][0]["author"]["display_name"] == "Ada Lovelace" and recs[0]["publication_year"] == 2020
    assert rl.parse_crossref("<html>") is None and rl.parse_crossref("{}") is None
    v = rl.verify_reference({"title": "Deep Residual Learning for Image Recognition", "authors": ["Kaiming He"], "year": 2016})
    assert v["status"] == "verified" and v["by"] == "crossref-title" and v["matched_doi"] == "10.1109/cvpr.2016.90"
    assert [u for u, _ in fake] == [rl.CROSSREF]
    assert "He 2016" in fake[0][1]["query.bibliographic"] or "he 2016" in fake[0][1]["query.bibliographic"]


def test_a_doi_openalex_cannot_answer_is_looked_up_at_crossref(monkeypatch):
    def fetch(url, params=None):
        if url.startswith(rl.OPENALEX):
            return 429, ""  # OpenAlex refuses everything
        if url == rl.CROSSREF + "/10.1109/CVPR.2016.90":
            return 200, json.dumps({"message": cr("Deep Residual Learning for Image Recognition", 2016, ["Kaiming He", "Xiangyu Zhang"], "10.1109/CVPR.2016.90")})
        if url == rl.ARXIV and (params or {}).get("id_list") == "2007.11898":
            return 200, ATOM
        return 404, ""

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    v = rl.verify_reference({"doi": "10.1109/CVPR.2016.90", "title": "Deep Residual Learning for Image Recognition", "authors": ["Kaiming He"], "year": 2016})
    assert v["status"] == "verified" and v["by"] == "doi" and v["matched_doi"] == "10.1109/cvpr.2016.90"
    r = rl.lookup_reference("10.1109/CVPR.2016.90")
    assert r["found"] and r["source"] == "Crossref" and r["authors"][0] == "Kaiming He" and r["openalex_id"] is None
    a = rl.lookup_reference("10.48550/arXiv.2007.11898")  # an arXiv DOI goes to arXiv, not Crossref
    assert a["found"] and a["source"] == "arXiv" and a["title"].startswith("ORB-SLAM3")
    assert rl.lookup_reference("10.9999/nowhere")["problem"] == "Crossref has no such work"  # OpenAlex did not answer


def test_citation_neighbours_without_openalex(monkeypatch):
    s2 = lambda key, *rows: json.dumps({"data": [{key: {"title": t, "year": y, "citationCount": c, "authors": [{"name": "A B"}], "externalIds": {"DOI": d}}} for t, y, c, d in rows]})
    state = {"refs": (200, s2("citedPaper", ("Ref One", 2012, 50, "10.1/R1"))), "cites": (200, s2("citingPaper", ("Small", 2020, 3, "10.1/C1"), ("Big", 2019, 900, "10.1/C2")))}

    def fetch(url, params=None):
        if url == rl.OPENALEX and "filter" in (params or {}):
            return 429, ""  # the list queries are refused: the free daily credit is spent
        if url.startswith(rl.OPENALEX):
            return 200, json.dumps(work("W3", "Deep Residual Learning for Image Recognition", 2016, ["Kaiming He"], "10.1109/cvpr.2016.90", 200000, refs=["W1"]))
        if url.endswith("/references"):
            return state["refs"]
        if url.endswith("/citations"):
            return state["cites"]
        if url.startswith(rl.CROSSREF + "/"):
            return 200, json.dumps({"message": {"reference": [{"article-title": "Deposited Ref", "author": "lecun", "year": "1998", "DOI": "10.1/DEP"}, {"key": "empty"}]}})
        return 404, ""

    monkeypatch.setattr(rl, "fetch", fetch)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    n = rl.citation_neighbours("10.1109/CVPR.2016.90", refs=5, cites=1)
    assert n["source"] == "Semantic Scholar" and n["references"][0]["title"] == "Ref One"
    assert [x["title"] for x in n["cited_by"]] == ["Big"] and n["cited_by_total"] == 200000  # the most cited of those listed
    state["refs"] = (429, "")  # Semantic Scholar refuses the reference list: Crossref's deposited list
    n = rl.citation_neighbours("10.1109/CVPR.2016.90", refs=5, cites=1)
    assert n["source"] == "Crossref and Semantic Scholar" and n["references"] == [{"openalex_id": None, "title": "Deposited Ref", "authors": ["lecun"], "year": 1998, "venue": None, "doi": "10.1/dep", "cited_by": None, "url": "https://doi.org/10.1/dep"}]
    state["cites"] = (429, "")
    n = rl.citation_neighbours("10.1109/CVPR.2016.90", refs=5, cites=1)
    assert n["source"] == "Crossref" and n["cited_by"] == [] and "citing papers could not be fetched" in n["notes"][0]


def test_outside_services_are_counted(monkeypatch):
    class Resp:
        status = 200

        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        if "semanticscholar" in req.full_url:
            raise rl.urllib.error.HTTPError(req.full_url, 429, "busy", {}, None)
        return Resp()

    monkeypatch.setattr(rl.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    monkeypatch.setattr(rl, "_stats", {"day": "", "services": {}})
    rl.fetch(rl.OPENAIRE, {"mainTitle": "x"})
    rl.fetch(rl.OPENAIRE, {"mainTitle": "x"})  # from the cache
    assert rl.fetch(rl.S2_MATCH, {"query": "x"})[0] == 429  # tried twice, counted once
    st = rl.service_stats()["services"]
    assert st["OpenAIRE"] == {"ok": 1, "cached": 1, "rate_limited": 0, "failed": 0} and st["Semantic Scholar"]["rate_limited"] == 1


def test_an_unknown_doi_alone_says_so(fake):
    v = rl.verify_reference({"doi": "10.9999/dead"})
    assert v == {"status": "unchecked", "problems": ["the DOI given is unknown to OpenAlex and Crossref"]}
