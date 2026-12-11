#!/usr/bin/env python3
"""reference-lookup: an MCP server (stdio) that checks whether references are real.

Standard library only. It asks five public, free services, none needing an account: Crossref
(api.crossref.org) and arXiv (export.arxiv.org) for searches by title, then OpenAIRE
(api.openaire.eu) and Semantic Scholar (api.semanticscholar.org), two broad indexes that also list
works with no DOI and no arXiv copy, when the first two found nothing; and OpenAlex
(api.openalex.org) only for works by DOI or id and their citations, never for a search. What leaves
the machine is the reference's identifiers and title, or the search words Claude composes for
search_works; the services see the request like any web request (address, user agent). Nothing is
stored anywhere.

Tools: verify_reference, verify_bibtex, lookup_reference, search_works, citation_neighbours.
"""

from __future__ import annotations

import collections
import difflib
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

OPENALEX = "https://api.openalex.org/works"
CROSSREF = "https://api.crossref.org/works"
CROSSREF_SELECT = "DOI,title,author,issued,container-title,is-referenced-by-count,URL,type"
CROSSREF_MAILTO = os.environ.get("CROSSREF_MAILTO", "").strip()  # optional: Crossref's 'polite' pool
CROSSREF_PAUSE_S = 0.25  # at most four Crossref calls a second, shared by every thread
ARXIV = "https://export.arxiv.org/api/query"
UA = "research-desk-reference-lookup/0.2 (Claude plugin; +https://github.com/najikay/claude-research-skills)"
FIELDS = "id,title,doi,publication_year,cited_by_count,authorships,primary_location,referenced_works"
PAUSE_S = 0.25  # polite spacing between OpenAlex calls
ARXIV_PAUSE_S = 3.0  # arXiv asks for one request every three seconds
REQUEST_TIMEOUT_S = 10
BATCH_DEADLINE_S = 150  # verify_bibtex returns what it has by then
MAX_RETRY_WAIT_S = 2.0  # a 429/503 asking for a longer wait is reported at once, never waited out
ARXIV_MAX_QUEUE_S = 8.0  # a title search on arXiv is skipped when the shared queue is longer than this
OPENALEX_API_KEY = os.environ.get("OPENALEX_API_KEY", "").strip()  # optional; DOI and id lookups are free without it
# The broad indexes, asked only when Crossref and arXiv found nothing. OpenAIRE allows 7,200 requests an
# hour with no account; Semantic Scholar's keyless pool is shared and often answers 429, so it is a second
# opinion, never the only road.
OPENAIRE = "https://api.openaire.eu/graph/v2/researchProducts"
OPENAIRE_PAGE = 20
OPENAIRE_PAUSE_S = 0.6  # at most 6,000 calls an hour, under OpenAIRE's 7,200
S2 = "https://api.semanticscholar.org/graph/v1/paper"
S2_MATCH = S2 + "/search/match"
S2_FIELDS = "title,year,authors,externalIds,venue,citationCount,url"
S2_API_KEY = os.environ.get("S2_API_KEY", "").strip()  # optional
CACHE_TTL_S = 12 * 3600  # the same famous papers are checked again and again
CACHE_MAX = 4000
_last_arxiv_call = 0.0  # the next free arXiv slot, shared by every thread of the HTTP transport
_arxiv_lock = threading.Lock()
NS = {"a": "http://www.w3.org/2005/Atom"}
PROTOCOL_VERSION = "2025-06-18"
INFO = {"name": "reference-lookup", "version": "0.4.5"}
INSTRUCTIONS = (
    "Check references against Crossref, arXiv, OpenAIRE, Semantic Scholar and OpenAlex. verify_reference takes one reference "
    "(title, authors, year, doi, arxiv) and returns verified / mismatch / not_found / unchecked "
    "with the reasons; verify_bibtex does the same for a whole .bib text. lookup_reference turns "
    "a DOI, arXiv id or OpenAlex id into clean metadata; search_works finds candidate papers by "
    "words; citation_neighbours lists what a paper cites and what cites it."
)


# -- HTTP (replaceable in tests) ----------------------------------------------------------------
def fetch(url: str, params: dict[str, str] | None = None) -> tuple[int, str]:
    """GET → (status, body). Network errors come back as (0, message); never raises.

    arXiv calls are spaced three seconds apart (its API terms); a 429 or 503 from either
    service is retried once after the Retry-After it names (default 5 s).
    """
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    service = _service_of(url)
    hit = _cache_get(url)
    if hit is not None:
        _count(service, "cached")
        return hit
    sent = url
    if OPENALEX_API_KEY and url.startswith(OPENALEX):  # the key goes on the wire, never into the cache key
        sent = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode({'api_key': OPENALEX_API_KEY})}"
    if CROSSREF_MAILTO and url.startswith(CROSSREF):
        sent = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode({'mailto': CROSSREF_MAILTO})}"
    for attempt in (1, 2):
        if url.startswith(ARXIV):
            _pace_arxiv()
        elif url.startswith(CROSSREF):
            _pace_crossref()
        elif url.startswith(OPENAIRE):
            _pace_openaire()
        try:
            headers = {"User-Agent": UA, "Accept": "application/json, text/xml"}
            if S2_API_KEY and url.startswith(S2):
                headers["x-api-key"] = S2_API_KEY
            req = urllib.request.Request(sent, headers=headers)
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as r:  # noqa: S310 - https to two known hosts
                out = r.status, r.read().decode("utf-8", errors="replace")
                _cache_put(url, out)
                _count(service, "ok")
                return out
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _cache_put(url, (404, ""))
                _count(service, "ok")  # 'no such work' is an answer
                return 404, ""
            if e.code in (429, 503) and attempt == 1:
                # Semantic Scholar's shared keyless pool refuses about every other call and names no wait:
                # one more try a second later usually gets through
                default = 1.0 if service == "Semantic Scholar" else 5.0
                try:
                    delay = float(e.headers.get("Retry-After") or default)
                except ValueError:
                    delay = default
                if delay <= MAX_RETRY_WAIT_S:  # a short pause is worth it; a long one would hang the chat
                    time.sleep(max(delay, 0.5))
                    continue
            _count(service, "rate_limited" if e.code == 429 else "failed")
            return e.code, ""
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            _count(service, "failed")
            return 0, str(e)[:160]
    return 0, "retry failed"


_stats: dict[str, Any] = {"day": "", "services": {}}
_stats_lock = threading.Lock()


def _service_of(url: str) -> str:
    for name, prefix in (("Crossref", CROSSREF), ("arXiv", ARXIV), ("OpenAIRE", OPENAIRE), ("Semantic Scholar", S2), ("OpenAlex", OPENALEX)):
        if url.startswith(prefix):
            return name
    return "other"


def _count(service: str, what: str) -> None:
    """Today's (UTC) tally per outside service: ok, cached, rate_limited, failed. Counts only, no content."""
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _stats_lock:
        if _stats["day"] != day:
            _stats["day"], _stats["services"] = day, {}
        row = _stats["services"].setdefault(service, {"ok": 0, "cached": 0, "rate_limited": 0, "failed": 0})
        row[what] += 1


def service_stats() -> dict:
    with _stats_lock:
        return {"day": _stats["day"], "services": {k: dict(v) for k, v in sorted(_stats["services"].items())}}


def _pace_arxiv() -> None:
    """One arXiv call per three seconds across every thread: each caller reserves the next free slot
    under the lock and sleeps outside it, so concurrent callers queue without blocking each other."""
    global _last_arxiv_call
    with _arxiv_lock:
        slot = max(time.monotonic(), _last_arxiv_call + ARXIV_PAUSE_S)
        _last_arxiv_call = slot
    wait = slot - time.monotonic()
    if wait > 0:
        time.sleep(wait)


_cache: collections.OrderedDict[str, tuple[float, tuple[int, str]]] = collections.OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(url: str) -> tuple[int, str] | None:
    with _cache_lock:
        hit = _cache.get(url)
        if hit is None:
            return None
        if time.monotonic() - hit[0] > CACHE_TTL_S:
            del _cache[url]
            return None
        _cache.move_to_end(url)
        return hit[1]


def _cache_put(url: str, value: tuple[int, str]) -> None:
    with _cache_lock:
        _cache[url] = (time.monotonic(), value)
        _cache.move_to_end(url)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)


_last_crossref_call = 0.0
_crossref_lock = threading.Lock()


def _pace_crossref() -> None:
    global _last_crossref_call
    with _crossref_lock:
        slot = max(time.monotonic(), _last_crossref_call + CROSSREF_PAUSE_S)
        _last_crossref_call = slot
    wait = slot - time.monotonic()
    if wait > 0:
        time.sleep(wait)


_last_openaire_call = 0.0
_openaire_lock = threading.Lock()


def _pace_openaire() -> None:
    global _last_openaire_call
    with _openaire_lock:
        slot = max(time.monotonic(), _last_openaire_call + OPENAIRE_PAUSE_S)
        _last_openaire_call = slot
    wait = slot - time.monotonic()
    if wait > 0:
        time.sleep(wait)


def arxiv_wait_s() -> float:
    """How long a new arXiv call would wait now (for callers with a time budget)."""
    return max(0.0, _last_arxiv_call + ARXIV_PAUSE_S - time.monotonic())


def doi_path(doi: str) -> str:
    """A DOI as it goes into the OpenAlex URL: prefix stripped, spaces removed, reserved characters escaped."""
    d = re.sub(r"^\s*(https?://(dx\.)?doi\.org/|doi:)\s*", "", doi.strip(), flags=re.I).replace(" ", "")
    return urllib.parse.quote(d, safe="/")


# -- matching ------------------------------------------------------------------------------------
LATEX_ACCENTS = {
    r"\\\"": "\u0308", r"\\'": "\u0301", r"\\`": "\u0300", r"\\^": "\u0302", r"\\~": "\u0303",
    r"\\c": "\u0327", r"\\v": "\u030c", r"\\=": "\u0304", r"\\.": "\u0307", r"\\u": "\u0306", r"\\H": "\u030b",
}


def delatex(t: str) -> str:
    """Turn LaTeX accents ({\\"u}, \\'e, {\\ss}) into plain characters and drop stray braces."""
    out = t
    for cmd, mark in LATEX_ACCENTS.items():
        out = re.sub(r"\{?" + cmd + r"\{?([A-Za-z])\}?\}?", lambda m, mark=mark: m.group(1) + mark, out)
    out = out.replace("{\\ss}", "ß").replace("\\ss", "ß").replace("{\\o}", "ø").replace("{\\O}", "Ø").replace("{\\ae}", "æ").replace("{\\l}", "ł")
    return re.sub(r"[{}]", "", unicodedata.normalize("NFC", out))


def fold(t: str) -> str:
    """Lowercase, accents stripped (NFKD minus combining marks), so Müller == Muller."""
    t = unicodedata.normalize("NFKD", delatex(t)).lower()
    return "".join(c for c in t if not unicodedata.combining(c))


def _norm_title(t: str) -> list[str]:
    return [w for w in re.sub(r"[^\w ]+", " ", fold(t), flags=re.UNICODE).replace("_", " ").split() if len(w) > 1]


def title_similarity(a: str, b: str) -> float:
    """Token overlap of two titles in [0, 1]; letters-only similarity rescues hyphen/spelling variants."""
    la, lb = _norm_title(a), _norm_title(b)
    ta, tb = set(la), set(lb)
    if not ta or not tb:
        return 0.0
    joined = difflib.SequenceMatcher(None, "".join(la), "".join(lb), autojunk=False).ratio()
    return max(len(ta & tb) / len(ta | tb), joined if joined >= 0.9 else 0.0)


def author_list(v: Any) -> list[str]:
    """Authors as a list from a list, an 'A and B' string, 'A; B' or one name."""
    if isinstance(v, str):
        parts = re.split(r"\s+and\s+|;|\n", v) if (" and " in v or ";" in v or "\n" in v) else [v]
        return [p.strip() for p in parts if p.strip()]
    return [str(a).strip() for a in (v or []) if str(a).strip()]


def year_of(v: Any) -> int | None:
    """The four-digit year in 2021, '2021', '2021/22' or 'n.d.' (None when none)."""
    m = re.search(r"(?<!\d)(1[6-9]\d\d|20\d\d)(?!\d)", str(v or ""))
    return int(m.group(1)) if m else None


SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md"}


def surname(name: str) -> str:
    """Family name, folded: 'Vaswani, Ashish', 'Ashish Vaswani', 'King Jr., Martin' → vaswani / king."""
    name = fold(name)
    if "," in name:
        family = name.split(",")[0]
        parts = [w for w in re.sub(r"[.]", " ", family).split() if w not in SUFFIXES]
        return parts[-1] if parts else ""
    parts = [w for w in re.sub(r"[.]", " ", name).split() if w not in SUFFIXES]
    return parts[-1] if parts else ""


def parse_arxiv(xml: str) -> list[dict]:
    """arXiv Atom feed → OpenAlex-shaped records."""
    try:
        root = ET.fromstring(xml)  # noqa: S314 - feed from export.arxiv.org over https
    except ET.ParseError:
        return []
    out = []
    for e in root.findall("a:entry", NS):
        title = " ".join((e.findtext("a:title", default="", namespaces=NS) or "").split())
        if not title or title == "Error":
            continue
        aid = (e.findtext("a:id", default="", namespaces=NS) or "").strip()
        published = (e.findtext("a:published", default="", namespaces=NS) or "")[:4]
        doi = (e.findtext("arxiv:doi", default="", namespaces={"arxiv": "http://arxiv.org/schemas/atom"}) or "").strip()
        out.append(
            {
                "id": aid,
                "title": title,
                "publication_year": int(published) if published.isdigit() else None,
                "authorships": [
                    {"author": {"display_name": " ".join((n.text or "").split())}}
                    for n in e.findall("a:author/a:name", NS)
                ],
                "doi": f"https://doi.org/{doi}" if doi else None,
                "arxiv": re.sub(r"^https?://arxiv\.org/abs/", "", aid),
            }
        )
    return out


SKIP_CROSSREF_TYPES = {"peer-review", "component", "grant"}


def parse_crossref(body: str) -> list[dict] | None:
    """Crossref /works answer → OpenAlex-shaped records; None when the answer is unreadable."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    msg = data.get("message") if isinstance(data, dict) else None
    if not isinstance(msg, dict):
        return None
    items = msg.get("items") if "items" in msg else [msg]
    out = []
    for it in items or []:
        if not isinstance(it, dict) or it.get("type") in SKIP_CROSSREF_TYPES:
            continue
        title = re.sub(r"<[^>]+>", "", " ".join(((it.get("title") or [""])[0] or "").split()))
        if not title:
            continue
        parts = ((it.get("issued") or {}).get("date-parts") or [[None]])[0] or [None]
        names = []
        for a in it.get("author") or []:
            n = " ".join(x for x in (a.get("given"), a.get("family")) if x) or a.get("name") or ""
            if n:
                names.append(n)
        doi = str(it.get("DOI") or "").lower()
        out.append(
            {
                "id": f"https://doi.org/{doi}" if doi else it.get("URL"),
                "title": title,
                "publication_year": parts[0] if isinstance(parts[0], int) else None,
                "authorships": [{"author": {"display_name": n}} for n in names],
                "doi": f"https://doi.org/{doi}" if doi else None,
                "cited_by_count": it.get("is-referenced-by-count") or 0,
                "primary_location": {"landing_page_url": it.get("URL"), "source": {"display_name": (it.get("container-title") or [None])[0]}},
            }
        )
    return out


def parse_openaire(body: str) -> tuple[list[dict], int] | None:
    """OpenAIRE Graph answer → (OpenAlex-shaped records, how many works matched in all); None when unreadable."""
    try:
        data = json.loads(body)
        total = int((data.get("header") or {}).get("numFound") or 0)
        items = data.get("results") or []
    except (ValueError, TypeError, AttributeError):
        return None
    out = []
    for it in items:
        if not isinstance(it, dict) or it.get("type") not in (None, "publication"):
            continue  # datasets and software repositories named after a paper are not the paper
        title = re.sub(r"<[^>]+>", "", " ".join(str(it.get("mainTitle") or "").split()))
        if not title:
            continue
        # author names from DBLP carry a disambiguation number ("Jian Sun 0001")
        names = [re.sub(r"\s+\d{4}$", "", str(a.get("fullName") or "")).strip() for a in it.get("authors") or [] if isinstance(a, dict)]
        dois = [str(x.get("value") or "").lower() for x in it.get("pids") or [] if isinstance(x, dict) and x.get("scheme") == "doi"]
        doi = next((d for d in dois if not d.startswith("10.48550/")), dois[0] if dois else "")
        cites = ((it.get("indicators") or {}).get("citationImpact") or {}).get("citationCount") or 0
        out.append(
            {
                "id": f"https://doi.org/{doi}" if doi else f"https://explore.openaire.eu/search/publication?articleId={it.get('id')}",
                "title": title,
                "publication_year": year_of(str(it.get("publicationDate") or "")[:4]),
                "authorships": [{"author": {"display_name": n}} for n in names if n],
                "doi": f"https://doi.org/{doi}" if doi else None,
                "cited_by_count": int(cites),
                "primary_location": {"landing_page_url": f"https://doi.org/{doi}" if doi else None, "source": {"display_name": (it.get("container") or {}).get("name")}},
            }
        )
    return out, total


def parse_s2(body: str) -> list[dict] | None:
    """Semantic Scholar title-match answer → OpenAlex-shaped records; None when unreadable."""
    try:
        items = json.loads(body).get("data") or []
    except (ValueError, AttributeError):
        return None
    out = []
    for it in items:
        if not isinstance(it, dict) or not it.get("title"):
            continue
        doi = str((it.get("externalIds") or {}).get("DOI") or "").lower()
        out.append(
            {
                "id": f"https://doi.org/{doi}" if doi else it.get("url"),
                "title": " ".join(str(it["title"]).split()),
                "publication_year": it.get("year") if isinstance(it.get("year"), int) else None,
                "authorships": [{"author": {"display_name": a.get("name")}} for a in it.get("authors") or [] if isinstance(a, dict) and a.get("name")],
                "doi": f"https://doi.org/{doi}" if doi else None,
                "cited_by_count": it.get("citationCount") or 0,
                "primary_location": {"landing_page_url": it.get("url"), "source": {"display_name": it.get("venue") or None}},
            }
        )
    return out


def judge(ref: dict, work: dict, how: str) -> dict | None:
    """Compare a reference with one record; None when the titles are unrelated."""
    score = title_similarity(str(ref.get("title") or ""), str(work.get("title") or ""))
    if score < 0.6:
        return None
    problems: list[str] = []
    notes: list[str] = []
    if score < 0.9:
        problems.append(f"title differs: found “{work.get('title')}”")
    year, found_year = year_of(ref.get("year")), year_of(work.get("publication_year"))
    mine = surname((author_list(ref.get("authors")) or [""])[0])
    theirs = [surname((a.get("author") or {}).get("display_name") or "") for a in work.get("authorships") or []]
    if mine and theirs and mine not in theirs:
        problems.append(f"first author “{author_list(ref.get('authors'))[0]}” is not among the authors found")
    if year and found_year and abs(year - found_year) > 1:
        # a year alone is weak evidence (preprint, proceedings and journal records differ; indexes date
        # reposts), so with the title and first author agreeing it makes the verdict partial, not wrong
        (problems if problems else notes).append(f"year {year} here, {found_year} there")
    if not mine:
        notes.append("no authors given, so only the title was compared")
    status = "mismatch" if problems else ("partial" if notes else "verified")
    return {
        "status": status,
        "by": how,
        "score": round(score, 2),
        "matched_title": work.get("title"),
        "matched_year": found_year,
        "matched_id": work.get("id"),
        "matched_doi": (work.get("doi") or "").replace("https://doi.org/", "") or None,
        "problems": problems,
        "notes": notes,
    }


def _rank(v: dict) -> tuple[int, int, float]:
    return (-len(v["problems"]), -len(v["notes"]), v["score"])


STATUS_ORDER = {"verified": 3, "partial": 2, "mismatch": 1}


def _crossref_query(ref: dict) -> str:
    """Title plus first author's family name and year: Crossref ranks the original over reprints with them."""
    bits = [str(ref.get("title") or "")]
    first = (author_list(ref.get("authors")) or [""])[0]
    if first:
        bits.append(surname(first))
    if year_of(ref.get("year")):
        bits.append(str(year_of(ref.get("year"))))
    return " ".join(b for b in bits if b)


def fetch_doi(doi: str) -> tuple[int, dict | None, str]:
    """A work by DOI → (status, OpenAlex-shaped record, service). OpenAlex first (free, and it carries the
    citation graph); when it does not know the DOI or cannot answer, Crossref, or arXiv for an arXiv DOI.
    404 means every service that answered does not know it."""
    path = doi_path(doi)
    status, body = fetch(f"{OPENALEX}/https://doi.org/{path}", {"select": FIELDS})
    if status == 200:
        try:
            data = json.loads(body)
            if isinstance(data, dict) and data.get("title"):
                return 200, data, "OpenAlex"
        except ValueError:
            pass
        status = 0
    m = re.fullmatch(r"10\.48550/arxiv\.(.+?)(?:v\d+)?", path, flags=re.I)
    if m:
        s2, b2 = fetch(ARXIV, {"id_list": urllib.parse.unquote(m.group(1)), "max_results": "1"})
        recs = parse_arxiv(b2) if s2 == 200 else []
        second, service = (404 if s2 == 200 and not recs else s2), "arXiv"
    else:
        s2, b2 = fetch(f"{CROSSREF}/{path}")
        recs = (parse_crossref(b2) or []) if s2 == 200 else []
        second, service = (404 if s2 in (200, 404) and not recs else s2), "Crossref"
    if recs:
        return 200, recs[0], service
    if 404 in (status, second):  # named: the services that answered 'no such work'
        return 404, None, " and ".join(n for n, st in (("OpenAlex", status), (service, second)) if st == 404)
    return (status or second), None, f"OpenAlex and {service}"


SERVICE = {"doi": "OpenAlex", "arxiv": "arXiv", "crossref-title": "Crossref", "arxiv-title": "arXiv", "openaire-title": "OpenAIRE", "s2-title": "Semantic Scholar"}


def verify_reference(ref: dict, budget_s: float | None = None) -> dict:
    """Look one reference up: by DOI, then arXiv id, then title (Crossref, arXiv, and when neither has
    it the broad indexes OpenAIRE and Semantic Scholar); every candidate is judged, the year on our side."""
    steps: list[tuple[str, str, dict]] = []
    if ref.get("doi"):
        steps.append(("doi", f"{OPENALEX}/https://doi.org/{doi_path(str(ref['doi']))}", {"select": FIELDS}))
    if ref.get("arxiv"):
        aid = re.sub(r"v\d+$", "", re.sub(r"^(arxiv:|https?://arxiv\.org/abs/)", "", str(ref["arxiv"]).strip(), flags=re.I))
        steps.append(("arxiv", ARXIV, {"id_list": aid, "max_results": "1"}))
    if ref.get("title"):
        # Crossref first: free, no daily budget, and it lists DOI-registered works with their original year
        steps.append(("crossref-title", CROSSREF, {"query.bibliographic": _crossref_query(ref), "rows": "10", "select": CROSSREF_SELECT}))
        # then OpenAIRE, a broad index that also lists preprints and works with no DOI, and answers fast
        title = " ".join(re.sub(r'["\\]', " ", str(ref["title"])).split())
        steps.append(("openaire-title", OPENAIRE, {"mainTitle": title, "pageSize": str(OPENAIRE_PAGE)}))
        # then arXiv by title (one call every three seconds, so it comes after the fast ones): the newest
        # preprints reach it first. Skipped when the shared arXiv queue is long (a chat cannot wait) or
        # the batch budget is short.
        wait = arxiv_wait_s()
        if wait <= ARXIV_MAX_QUEUE_S and (budget_s is None or budget_s > ARXIV_PAUSE_S + wait + REQUEST_TIMEOUT_S):
            steps.append(("arxiv-title", ARXIV, {"search_query": 'ti:"' + title + '"', "max_results": "5"}))
        # last, Semantic Scholar as a second opinion when nothing was found and OpenAIRE could not say so
        steps.append(("s2-title", S2_MATCH, {"query": title, "fields": S2_FIELDS}))
    if not steps:
        return {"status": "unchecked", "problems": ["nothing to look up: give a title, a DOI or an arXiv id"]}
    best: dict | None = None
    failures: list[str] = []
    answered: set[str] = set()  # title searches that answered (with or without candidates)
    asked: list[str] = []
    broad_answer = False  # a broad index answered for the whole of its result list
    identifier_problem: str | None = None  # a DOI or arXiv id that resolves to some other paper
    identifier_note: str | None = None  # a DOI or arXiv id the service does not know
    for i, (how, url, params) in enumerate(steps):
        if how == "s2-title" and ((best is not None and best["status"] != "mismatch") or broad_answer):
            continue  # found already, or OpenAIRE showed everything it has under this title
        if i:
            time.sleep(PAUSE_S)
        asked.append(how)
        doi_work, doi_service = None, "OpenAlex"
        if how == "doi":
            status, doi_work, doi_service = fetch_doi(str(ref["doi"]))
            body = ""
        else:
            status, body = fetch(url, params)
        if status == 404:
            if how == "s2-title":  # Semantic Scholar's way of saying no title is close
                answered.add("Semantic Scholar")
                broad_answer = True
            if how in ("doi", "arxiv"):  # not proof the identifier is wrong (coverage gaps), so a note
                identifier_note = f"the {'DOI' if how == 'doi' else 'arXiv id'} given is unknown to {doi_service if how == 'doi' else 'arXiv'}"
            continue  # try the next way
        if status == 0 or status >= 400:
            failures.append(f"{doi_service if how == 'doi' else SERVICE[how]}: {'HTTP ' + str(status) if status else body or 'no answer'}")
            continue
        if how == "doi":
            cands = [doi_work] if doi_work else []
        elif how in ("arxiv", "arxiv-title"):
            cands = parse_arxiv(body)
            if how == "arxiv-title":
                answered.add("arXiv")
        elif how == "crossref-title":
            parsed = parse_crossref(body)
            if parsed is None:
                failures.append("Crossref: unreadable answer")
                continue
            cands = parsed
            answered.add("Crossref")
        elif how == "openaire-title":
            got = parse_openaire(body)
            if got is None:
                failures.append("OpenAIRE: unreadable answer")
                continue
            cands, total = got
            answered.add("OpenAIRE")
            # past one page the list is ranked loosely, so only a list seen whole counts as 'no such title'
            broad_answer = total <= OPENAIRE_PAGE
        elif how == "s2-title":
            parsed = parse_s2(body)
            if parsed is None:
                failures.append("Semantic Scholar: unreadable answer")
                continue
            cands = parsed
            answered.add("Semantic Scholar")
            broad_answer = True
        if how in ("doi", "arxiv") and cands and ref.get("title") and all(judge(ref, c, how) is None for c in cands):
            other = str(cands[0].get("title") or "?")
            identifier_problem = f"the {'DOI' if how == 'doi' else 'arXiv id'} given points to another paper: \u201c{other}\u201d"
        for c in cands:
            v = judge(ref, c, how)
            if v is not None and (best is None or _rank(v) > _rank(best)):
                best = v
        if best is not None and best["status"] == "verified":
            break
    if best is None:
        # absence is evidence only when a broad index answered in full: Crossref lists DOI-registered works
        # and arXiv preprints, so a conference paper with neither can be missing from both
        if not broad_answer:
            problems = [*failures, *([identifier_note] if identifier_note else [])]
            if answered:
                problems = [*problems, f"only {' and '.join(sorted(answered))} could be asked, and had no work with a similar title; that alone is not proof"]
            return {"status": "unchecked", "problems": problems + ([identifier_problem] if identifier_problem else [])}
        return {"status": "not_found", "by": ", then ".join(asked), "problems": ([identifier_problem] if identifier_problem else []) + ["no work with a similar title was found"], "notes": [f"could not also ask {f}" for f in failures]}
    if identifier_problem:  # the paper exists, but the identifier in the reference is wrong: never 'verified'
        best = {**best, "status": "mismatch", "problems": [identifier_problem, *best["problems"]]}
    elif identifier_note and best["status"] == "verified":
        best = {**best, "status": "partial", "notes": [identifier_note + "; matched by title instead", *best["notes"]]}
    return best


# -- bibtex ----------------------------------------------------------------------------------------
def _balanced(text: str, start: int) -> int:
    """Index just past the brace block that opens at ``start`` (text[start] == '{'), or -1."""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _split_entries(text: str) -> list[tuple[str, str, str]]:
    """(kind, citekey, body) for every @entry{key, ...}; @comment and @preamble are skipped, @string collected."""
    out = []
    pos = 0
    head = re.compile(r"@(\w+)\s*(?=[{(])")
    while True:
        m = head.search(text, pos)
        if not m:
            break
        kind = m.group(1).lower()
        open_at = m.end()
        end = _balanced(text, open_at) if text[open_at] == "{" else text.find(")", open_at) + 1
        if end <= 0:
            pos = open_at + 1
            continue
        pos = end  # whatever sits inside this block (an @entry inside an @comment) is not an entry
        inner = text[open_at + 1 : end - 1]
        if kind in ("comment", "preamble"):
            continue
        if kind == "string":
            out.append((kind, "", inner))
            continue
        km = re.match(r"\s*([^,\s]+)\s*,", inner)
        if not km:
            continue
        out.append((kind, km.group(1), inner[km.end() :]))
    return out


def _fields(body: str, strings: dict[str, str]) -> dict[str, str]:
    """name = {value} | "value" | bare, with nested braces kept whole and @string names expanded."""
    fields: dict[str, str] = {}
    i = 0
    while i < len(body):
        m = re.compile(r"\s*(\w+)\s*=\s*").match(body, i)
        if not m:
            nxt = body.find(",", i)
            if nxt < 0:
                break
            i = nxt + 1
            continue
        name, i = m.group(1).lower(), m.end()
        parts: list[str] = []
        while i < len(body):
            if body[i] == "{":
                end = _balanced(body, i)
                if end < 0:
                    end = len(body)
                parts.append(body[i + 1 : end - 1])
                i = end
            elif body[i] == '"':
                j = i + 1
                while j < len(body) and body[j] != '"':
                    j += 2 if body[j] == "\\" else 1
                parts.append(body[i + 1 : j])
                i = j + 1
            else:
                bm = re.compile(r"\s*([^,#{}\"]+)").match(body, i)
                raw = (bm.group(1).strip() if bm else "")
                parts.append(strings.get(raw.lower(), raw))
                i = bm.end() if bm else len(body)
            tail = re.compile(r"\s*#\s*").match(body, i)
            if tail:  # "a" # "b" concatenation
                i = tail.end()
                continue
            break
        value = "".join(parts)
        fields[name] = delatex(value).strip()
        nxt = body.find(",", i)
        if nxt < 0:
            break
        i = nxt + 1
    return fields


def parse_bibtex(text: str) -> list[dict]:
    """A small .bib parser: braces, quotes, nesting, @string macros; @comment and @preamble are ignored.

    Duplicate citekeys are kept (each gets a ``duplicate_of`` note) so the caller can report them.
    """
    strings: dict[str, str] = {}
    out: list[dict] = []
    seen: dict[str, int] = {}
    for kind, key, body in _split_entries(text):
        if kind == "string":
            for sm in re.finditer(r"(\w+)\s*=\s*(\{[^{}]*\}|\"[^\"]*\")", body):
                strings[sm.group(1).lower()] = sm.group(2)[1:-1]
            continue
        fields = _fields(body, strings)
        eprint = fields.get("eprint", "")
        is_arxiv = "arxiv" in fields.get("archiveprefix", "").lower() or bool(re.match(r"^\d{4}\.\d{4,5}", eprint))
        ref = {
            "citekey": key,
            "kind": kind,
            "title": fields.get("title"),
            "authors": author_list(fields.get("author", "")),
            "year": fields.get("year"),
            "doi": fields.get("doi"),
            "arxiv": eprint if (eprint and is_arxiv) else None,
            "venue": fields.get("journal") or fields.get("booktitle"),
        }
        if key in seen:
            ref["duplicate_of"] = key
        seen[key] = seen.get(key, 0) + 1
        out.append(ref)
    return out


def verify_bibtex(text: str, limit: int = 60) -> dict:
    """Every entry (up to ``limit``) gets its own verdict; one bad entry never spoils the batch.

    The batch stops at ``BATCH_DEADLINE_S`` and says how many entries it did not reach.
    """
    refs = parse_bibtex(text)
    skipped = max(0, len(refs) - limit)
    refs = refs[:limit]
    rows = []
    t0 = time.monotonic()
    stopped = None
    for i, ref in enumerate(refs):
        if time.monotonic() - t0 > BATCH_DEADLINE_S:
            stopped = f"stopped after {i} entries: time limit; call again with the rest"
            break
        if i:
            time.sleep(PAUSE_S)
        try:
            v = verify_reference(ref, budget_s=BATCH_DEADLINE_S - (time.monotonic() - t0))
        except Exception as e:  # noqa: BLE001 - one odd entry is reported, the others go on
            v = {"status": "unchecked", "problems": [f"could not check: {type(e).__name__}: {str(e)[:120]}"]}
        if ref.get("duplicate_of"):
            v = {**v, "problems": [f"duplicate citekey {ref['citekey']}", *v.get("problems", [])]}
        rows.append({"citekey": ref["citekey"], "title": ref.get("title"), **v})
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    out = {"entries": len(refs), "counts": counts, "results": rows}
    if stopped:
        out["stopped"] = stopped
    if skipped:
        out["skipped"] = f"{skipped} entries beyond the first {limit} were not checked"
    return out


# -- lookups --------------------------------------------------------------------------------------
def _work_record(w: dict) -> dict:
    loc = w.get("primary_location") or {}
    return {
        "openalex_id": str(w.get("id") or "").rsplit("/", 1)[-1] if "openalex.org" in str(w.get("id") or "") else None,
        "title": w.get("title") or "",
        "authors": [((a.get("author") or {}).get("display_name") or "") for a in (w.get("authorships") or [])],
        "year": w.get("publication_year"),
        "venue": (loc.get("source") or {}).get("display_name"),
        "doi": (w.get("doi") or "").replace("https://doi.org/", "") or None,
        "cited_by": w.get("cited_by_count") or 0,
        "url": loc.get("landing_page_url") or w.get("id"),
    }


def lookup_reference(ident: str) -> dict:
    ident = ident.strip()
    if re.search(r"10\.\d{4,9}/\S+", ident):
        doi = re.search(r"(10\.\d{4,9}/\S+)", ident).group(1)
        status, work, service = fetch_doi(doi)
        if status == 200 and work:
            return {"found": True, "ident": ident, **_work_record(work), **({} if service == "OpenAlex" else {"source": service})}
        if status == 404:
            return {"found": False, "ident": ident, "problem": f"{service} {'have' if ' and ' in service else 'has'} no such work"}
        return {"found": False, "ident": ident, "problem": f"{service}: {'HTTP ' + str(status) if status else 'no answer'}"}
    if re.fullmatch(r"(?:https://openalex\.org/)?W\d+", ident):
        status, body = fetch(f"{OPENALEX}/{ident.rsplit('/', 1)[-1]}", {"select": FIELDS})
        if status == 404:
            return {"found": False, "ident": ident, "problem": "OpenAlex has no such work"}
        if status != 200:
            return {"found": False, "ident": ident, "problem": f"OpenAlex: {'HTTP ' + str(status) if status else body}"}
        return {"found": True, "ident": ident, **_work_record(json.loads(body))}
    if re.search(r"\d{4}\.\d{4,5}", ident):
        aid = re.search(r"(\d{4}\.\d{4,5})", ident).group(1)
        status, body = fetch(ARXIV, {"id_list": aid, "max_results": "1"})
        recs = parse_arxiv(body) if status == 200 else []
        if not recs:
            return {"found": False, "ident": ident, "problem": "arXiv has no such id" if status == 200 else f"arXiv: {body or 'HTTP ' + str(status)}"}
        r = recs[0]
        return {"found": True, "ident": ident, "title": r["title"], "authors": [a["author"]["display_name"] for a in r["authorships"]], "year": r["publication_year"], "venue": "arXiv", "arxiv": r["arxiv"], "doi": (r.get("doi") or "").replace("https://doi.org/", "") or None, "url": r["id"]}
    return {"found": False, "ident": ident, "problem": "give a DOI (10.xxxx/...), an arXiv id (2504.20339) or an OpenAlex id (W...)"}


def search_works(query: str, limit: int = 8) -> dict:
    n = max(1, min(limit, 25))
    status, body = fetch(CROSSREF, {"query.bibliographic": query, "rows": str(n), "select": CROSSREF_SELECT})
    found = parse_crossref(body) if status == 200 else None
    if found:
        return {"query": query, "source": "Crossref", "results": [_work_record(w) for w in found]}
    crossref_problem = None if found is not None else f"Crossref: {'HTTP ' + str(status) if status else body}"
    # Crossref has nothing (or did not answer): OpenAIRE also lists works with no DOI
    status, body = fetch(OPENAIRE, {"mainTitle": " ".join(re.sub(r'["\\]', " ", query).split()), "pageSize": str(n)})
    got = parse_openaire(body) if status == 200 else None
    if got is None:
        problem = f"OpenAIRE: {'HTTP ' + str(status) if status else body or 'unreadable answer'}"
        return {"query": query, "results": [], "problem": f"{crossref_problem}; {problem}" if crossref_problem else problem}
    return {"query": query, "source": "OpenAIRE", "results": [_work_record(w) for w in got[0]]}


S2_SAMPLE = 100  # Semantic Scholar cannot sort citing papers, so the most cited are picked from this many


def _openalex_neighbours(wid: str, refs: int, cites: int) -> dict | None:
    """The citation graph from OpenAlex; None when it cannot answer in full. Its list queries draw on a
    small free daily credit (about 1,000 a day for an address with no key), so there is a second road."""
    status, body = fetch(f"{OPENALEX}/{wid}", {"select": FIELDS})
    if status != 200:
        return None
    work = json.loads(body)
    ref_ids = [str(x).rsplit("/", 1)[-1] for x in (work.get("referenced_works") or [])][: max(0, min(refs, 50))]
    references: list[dict] = []
    if ref_ids:
        time.sleep(PAUSE_S)
        s2, b2 = fetch(OPENALEX, {"filter": "openalex:" + "|".join(ref_ids), "select": FIELDS, "per-page": "50"})
        if s2 != 200:
            return None
        references = [_work_record(w) for w in json.loads(b2).get("results") or []]
    citing: list[dict] = []
    if cites > 0:
        time.sleep(PAUSE_S)
        s3, b3 = fetch(OPENALEX, {"filter": f"cites:{wid}", "sort": "cited_by_count:desc", "select": FIELDS, "per-page": str(max(1, min(cites, 25)))})
        if s3 != 200:
            return None
        citing = [_work_record(w) for w in json.loads(b3).get("results") or []]
    return {"references": references, "cited_by": citing, "cited_by_total": work.get("cited_by_count"), "source": "OpenAlex"}


def _crossref_references(doi: str, refs: int) -> list[dict] | None:
    """The reference list the publisher deposited at Crossref; entries carry what was deposited, often less than a full record."""
    status, body = fetch(f"{CROSSREF}/{doi_path(doi)}")
    if status != 200:
        return None
    try:
        items = (json.loads(body).get("message") or {}).get("reference") or []
    except (ValueError, AttributeError):
        return None
    out = []
    for it in items:
        title = it.get("article-title") or it.get("volume-title") or it.get("unstructured") or ""
        if not (title or it.get("DOI")):
            continue
        d = str(it.get("DOI") or "").lower() or None
        out.append({"openalex_id": None, "title": " ".join(str(title).split()), "authors": [it["author"]] if it.get("author") else [], "year": year_of(it.get("year")), "venue": it.get("journal-title"), "doi": d, "cited_by": None, "url": f"https://doi.org/{d}" if d else None})
    return out[: max(0, min(refs, 50))]


def _fallback_neighbours(doi: str, refs: int, cites: int) -> dict:
    """The citation graph without OpenAlex: Semantic Scholar, and Crossref for the reference list when it refuses."""
    notes: list[str] = []
    pid = f"{S2}/DOI:{doi_path(doi)}"
    references: list[dict] | None = None
    ref_source = None
    if refs > 0:
        status, body = fetch(f"{pid}/references", {"fields": S2_FIELDS, "limit": str(max(1, min(refs, 50)))})
        got = parse_s2(json.dumps({"data": [x.get("citedPaper") or {} for x in json.loads(body).get("data") or []]})) if status == 200 else None
        if got is not None:
            references, ref_source = [_work_record(w) for w in got], "Semantic Scholar"
        else:
            references = _crossref_references(doi, refs)
            ref_source = "Crossref" if references is not None else None
            if references is None:
                notes.append("the reference list could not be fetched (Semantic Scholar and Crossref did not answer)")
    citing: list[dict] | None = None
    if cites > 0:
        time.sleep(PAUSE_S)
        status, body = fetch(f"{pid}/citations", {"fields": S2_FIELDS, "limit": str(S2_SAMPLE)})
        got = parse_s2(json.dumps({"data": [x.get("citingPaper") or {} for x in json.loads(body).get("data") or []]})) if status == 200 else None
        if got is None:
            notes.append("the citing papers could not be fetched (Semantic Scholar did not answer); try again in a minute")
        else:
            got.sort(key=lambda w: -(w.get("cited_by_count") or 0))
            citing = [_work_record(w) for w in got[: max(1, min(cites, 25))]]
            if len(got) >= S2_SAMPLE:
                notes.append(f"cited_by holds the most cited of {S2_SAMPLE} citing papers Semantic Scholar listed, not of all of them")
    return {"references": references or [], "cited_by": citing or [], "cited_by_total": None, "source": " and ".join(dict.fromkeys(x for x in (ref_source, "Semantic Scholar" if citing is not None else None) if x)) or None, "notes": notes}


def citation_neighbours(ident: str, refs: int = 10, cites: int = 8) -> dict:
    base = lookup_reference(ident)
    if not base.get("found"):
        return {"ident": ident, "problem": base.get("problem")}
    got = _openalex_neighbours(base["openalex_id"], refs, cites) if base.get("openalex_id") else None
    if got is None:
        if not base.get("doi"):
            return {"ident": ident, "problem": "only DOIs and OpenAlex ids have a citation graph here"}
        got = _fallback_neighbours(base["doi"], refs, cites)
        if got["source"] is None:
            return {"ident": ident, "paper": base, "problem": "; ".join(got["notes"])}
        if got["cited_by_total"] is None:
            got["cited_by_total"] = base.get("cited_by")
    return {"paper": base, **got}


# -- MCP over stdio ---------------------------------------------------------------------------------
def _tool(name: str, title: str, desc: str, props: dict, required: list[str] | None = None) -> dict:
    schema: dict = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    # Every tool only reads from two public services: the annotation lets Claude run it without a per-call prompt.
    return {"name": name, "title": title, "description": desc, "inputSchema": schema, "annotations": {"title": title, "readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}}


TOOLS = [
    _tool(
        "verify_reference",
        "Verify a reference",
        "Check one reference by DOI (OpenAlex), arXiv id, then title (Crossref and arXiv, then the broad indexes OpenAIRE and Semantic Scholar). Returns status verified (title, first author and year agree) | partial (title agrees; the year is off or no authors were given) | mismatch (wrong first author or title, or a DOI/arXiv id that points elsewhere) | not_found (a broad index answered and has no such title) | unchecked (the services could not be asked), with the matched record and the reasons. Give as much as you have; a generic title alone is weak evidence.",
        {
            "title": {"type": "string"},
            "authors": {"type": "array", "items": {"type": "string"}, "description": "author names, first author first"},
            "year": {"type": ["string", "integer"]},
            "doi": {"type": "string"},
            "arxiv": {"type": "string", "description": "arXiv id like 2504.20339"},
        },
    ),
    _tool("verify_bibtex", "Verify a BibTeX file", "Check every entry of a BibTeX text (up to 60) and return a verdict per citekey plus counts.", {"bibtex": {"type": "string"}}, ["bibtex"]),
    _tool("lookup_reference", "Look up a paper", "Clean metadata (title, authors, year, venue, DOI) for a DOI, arXiv id or OpenAlex id.", {"ident": {"type": "string"}}, ["ident"]),
    _tool("search_works", "Search papers by title words", "Find candidate papers by words in the title (Crossref, then OpenAIRE). Use to resolve a vague reference before verifying it.", {"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 25}}, ["query"]),
    _tool("citation_neighbours", "Citation neighbours", "What a paper cites (its first references) and the most-cited papers citing it, for a DOI or OpenAlex id.", {"ident": {"type": "string"}, "refs": {"type": "integer", "minimum": 0, "maximum": 50}, "cites": {"type": "integer", "minimum": 0, "maximum": 25}}, ["ident"]),
]


def call(name: str, args: dict) -> str:
    if name == "verify_reference":
        return json.dumps(verify_reference(args), ensure_ascii=False, indent=1)
    if name == "verify_bibtex":
        return json.dumps(verify_bibtex(str(args.get("bibtex") or "")), ensure_ascii=False, indent=1)
    if name == "lookup_reference":
        return json.dumps(lookup_reference(str(args.get("ident") or "")), ensure_ascii=False, indent=1)
    if name == "search_works":
        limit = args.get("limit", 8)
        return json.dumps(search_works(str(args.get("query") or ""), int(8 if limit is None else limit)), ensure_ascii=False, indent=1)
    if name == "citation_neighbours":
        refs = args.get("refs", 10)
        cites = args.get("cites", 8)
        return json.dumps(citation_neighbours(str(args.get("ident") or ""), int(10 if refs is None else refs), int(8 if cites is None else cites)), ensure_ascii=False, indent=1)
    raise ValueError(f"unknown tool: {name}")


def handle(msg: Any) -> dict | None:
    """One JSON-RPC message → a response, or None for a notification. Never raises."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "a request must be a JSON object"}}
    rid, method, params = msg.get("id"), msg.get("method", ""), msg.get("params")
    if params is None:
        params = {}
    if rid is None:
        return None  # a notification (initialized, cancelled, progress): nothing to answer
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "params must be an object"}}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": INFO, "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name", ""))
        if name not in {t["name"] for t in TOOLS}:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "arguments must be an object"}}
        try:
            text = call(name, dict(arguments))
        except Exception as e:  # noqa: BLE001 - a tool error is an answer, not a crash
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}}
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": False}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> None:
    """Newline-delimited JSON-RPC over stdin/stdout, as the MCP stdio transport specifies.

    UTF-8 on both pipes whatever the platform's default (Windows consoles default to a code page),
    and no input can stop the loop: bad JSON gets -32700, anything else an error answer.
    """
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        try:
            out = handle(msg)
        except Exception as e:  # noqa: BLE001 - the loop must survive anything
            rid = msg.get("id") if isinstance(msg, dict) else None
            out = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"internal error: {type(e).__name__}"}}
        if out is not None:
            sys.stdout.write(json.dumps(out, ensure_ascii=True) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
