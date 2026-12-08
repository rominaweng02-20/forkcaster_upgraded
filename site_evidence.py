"""Read a restaurant's own website for evidence about diet options, outdoor seating and groups.

OpenStreetMap tags diet on about 10% of places, so most answers would be "unknown". Half of the
places list a website, and menus and event pages say what the map cannot. This module fetches a
few pages and pulls out the sentences that mention each topic.

Deliberately no model in the loop: it finds sentences with keywords (evidence.yaml), skips ones
that are negated, and returns the quote and its URL. A quote is always a real substring of a page
the restaurant published, and page text is never given to a model, so a page cannot instruct the
agent. Websites come from map tags, so every fetch is treated as untrusted:
  - only http/https, only public IP addresses (no localhost or internal networks), few redirects
  - robots.txt is honored, pages are size-capped, results are cached
Standard library plus requests.
"""

from __future__ import annotations

import bisect
import hashlib
import ipaddress
import json
import os
import re
import socket
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, wait
from html.parser import HTMLParser
from pathlib import Path
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import yaml

CONFIG_PATH = Path(__file__).parent / "skills" / "menu-evidence" / "evidence.yaml"
MAX_REDIRECTS = 3


def config() -> dict:
    return yaml.safe_load(Path(os.environ.get("FORKCASTER_EVIDENCE_CONFIG") or CONFIG_PATH).read_text())


# ------------------------------------------------------------------ safe fetching

class FetchError(Exception):
    pass


def _is_public(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def _fixture_path(url: str) -> Path | None:
    """Tests serve pages from a folder instead of the network (FORKCASTER_FIXTURE_DIR)."""
    folder = os.environ.get("FORKCASTER_FIXTURE_DIR")
    if not folder:
        return None
    u = urlparse(url)
    path = u.path.strip("/").replace("/", "_")
    return Path(folder) / (f"{u.hostname}__{path}.html" if path else f"{u.hostname}.html")


def http_get(url: str, cfg: dict, accept_robots_txt: bool = False) -> tuple[str, str]:
    """Return (text, final_url) or raise FetchError. Follows at most 3 redirects, rechecking each hop."""
    fixture = _fixture_path(url)
    if fixture is not None:
        if not fixture.is_file():
            raise FetchError("not found")
        return fixture.read_text(), url
    import requests
    for _ in range(MAX_REDIRECTS + 1):
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise FetchError("not a web address")
        if not _is_public(u.hostname):
            raise FetchError("address is not public")
        try:
            r = requests.get(url, headers={"User-Agent": cfg["fetch"]["user_agent"]}, timeout=cfg["fetch"]["timeout_s"],
                             allow_redirects=False, stream=True)
        except requests.RequestException as exc:
            raise FetchError(type(exc).__name__) from exc
        if r.is_redirect and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            continue
        if r.status_code != 200:
            raise FetchError(f"status {r.status_code}")
        kind = r.headers.get("content-type", "")
        if not accept_robots_txt and "html" not in kind and "text" not in kind:
            raise FetchError("not a web page")
        try:
            body = r.raw.read(cfg["fetch"]["max_bytes"], decode_content=True)
        except Exception as exc:                  # urllib3 ReadTimeoutError, connection reset, bad encoding: not requests errors
            raise FetchError(type(exc).__name__) from exc
        finally:
            r.close()
        return body.decode(r.encoding or "utf-8", errors="replace"), url
    raise FetchError("too many redirects")


def allowed_by_robots(url: str, cfg: dict) -> bool:
    if _fixture_path(url) is not None:
        return True
    u = urlparse(url)
    try:
        text, _ = http_get(f"{u.scheme}://{u.netloc}/robots.txt", cfg, accept_robots_txt=True)
    except FetchError:
        return True                              # no robots.txt: allowed
    rp = robotparser.RobotFileParser()
    rp.parse(text.splitlines())
    return rp.can_fetch(cfg["fetch"]["user_agent"], url)


# ------------------------------------------------------------------ reading a page

class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._href = None
        self._anchor: list[str] = []
        self.description = ""

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            a = dict(attrs)
            key = (a.get("name") or a.get("property") or "").lower()
            if key in ("description", "og:description") and a.get("content") and not self.description:
                self.description = " ".join(a["content"].split())
        if tag in self.SKIP:
            self._skip += 1
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._anchor = []
        if tag in ("p", "li", "br", "div", "h1", "h2", "h3", "h4", "tr", "section"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join(self._anchor)))
            self._href = None

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)
            if self._href is not None:
                self._anchor.append(data.strip())


def page_description(html: str, limit: int = 220) -> str:
    """The page's own one-line description (its <meta name=description>), cut at a word boundary."""
    p = _Text()
    p.feed(html)
    d = p.description
    if len(d) > limit:
        d = d[:limit].rsplit(" ", 1)[0].rstrip(",;:- ") + "\u2026"
    return d


def read_page(html: str) -> tuple[str, list[tuple[str, str]]]:
    p = _Text()
    p.feed(html)
    text = re.sub(r"[ \t\r\f\v\xa0]+", " ", "".join(p.parts))
    return re.sub(r"\n\s*\n+", "\n", text).strip(), p.links


def related_pages(base_url: str, links: list[tuple[str, str]], cfg: dict) -> list[str]:
    """Same-site links that look like menu, event or group pages."""
    host = urlparse(base_url).hostname
    words = cfg["fetch"]["link_words"]
    out = []
    for href, anchor in links:
        url = urljoin(base_url, href.split("#")[0])
        u = urlparse(url)
        if u.scheme not in ("http", "https") or u.hostname != host or url == base_url or url in out:
            continue
        if re.search("|".join(words), (u.path + " " + anchor).lower()):
            out.append(url)
    return out


# ------------------------------------------------------------------ finding evidence

def _whole_words(text: str, start: int, end: int) -> str:
    """The text between two offsets, without a word cut in half at either end."""
    if start > 0 and text[start - 1].isalnum():
        while start < end and text[start].isalnum():
            start += 1
    if end < len(text) and text[end - 1].isalnum() and text[end].isalnum():
        while end > start and text[end - 1].isalnum():
            end -= 1
    return " ".join(text[start:end].split())


def _starts(text: str) -> list[int]:
    """Offsets where a sentence or a block of the page begins."""
    return sorted({0, *(m.end() for m in re.finditer(r"(?<=[.!?])\s+|\n+", text))})


def _sentence(text: str, starts: list[int], pos: int, end: int, lo: int = 25, hi: int = 230) -> str | None:
    """The whole sentence (or page block) around a match, if it reads like one: long enough, not a run-on."""
    k = bisect.bisect_right(starts, pos) - 1
    a = starts[k]
    b = next((x for x in starts[k + 1:] if x > end), len(text))
    sentence = " ".join(text[a:b].split())
    if not (lo <= len(sentence) <= hi) or len(sentence.split()) < 5 or sentence[0].islower():
        return None
    return sentence


def find_evidence(text: str, cfg: dict) -> dict[str, list[str]]:
    """topic -> short quotes: the sentence the keyword sits in. A keyword preceded by a negation within a few
    words is skipped. Atmosphere words ("vibrant", "relaxed") only count in a sentence that is about the room:
    "builds a vibrant neighborhood" says nothing about the restaurant."""
    neg = set(cfg["negations"])
    window = cfg["negation_window_words"]
    width = cfg["snippet_chars"]
    needs_context = {w.lower() for w in cfg.get("needs_context", [])}
    context = cfg.get("context_words", [])
    context_re = re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(w) for w in context) + r")(?:s)?(?![a-z])", re.I) if context else None
    off = cfg.get("off_topic_words", [])
    off_re = re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(w) for w in off) + r")(?:s)?(?![a-z])", re.I) if off else None
    starts = _starts(text)
    out: dict[str, list[str]] = {}
    for topic, words in cfg["topics"].items():
        quotes: list[str] = []
        for word in words:
            for m in re.finditer(r"(?<![a-z])" + re.escape(word) + r"(?:s|es)?(?![a-z])", text, re.I):
                before = re.findall(r"[\w']+", text[max(0, m.start() - 60):m.start()].lower())[-window:]
                if any(w in neg for w in before):
                    continue
                sentence = _sentence(text, starts, m.start(), m.end())
                if word.lower() in needs_context:
                    if not sentence or not context_re or not context_re.search(sentence):
                        continue                                  # an adjective alone is not evidence about the place
                    if sentence[-1] not in ".!?" or (off_re and off_re.search(sentence)):
                        continue                                  # a fragment, or about the neighbourhood, an artist, a cause
                    snippet = sentence
                else:
                    snippet = sentence or _whole_words(text, max(0, m.start() - width // 2), m.end() + width // 2)
                if len(re.findall(r"[$€£]\s?\d", snippet)) > cfg.get("max_prices_in_snippet", 1):
                    continue                                      # a menu price list is not a sentence about the place
                nearby = _whole_words(text, max(0, m.start() - width // 2), m.end() + width // 2).lower()
                if any(n in snippet.lower() or n in nearby for n in cfg.get("noise_words", [])):
                    continue                                      # reviews and testimonials are not the restaurant speaking
                if snippet.lower() not in (q.lower() for q in quotes) and not any(snippet in q or q in snippet for q in quotes):
                    quotes.append(snippet)
                if len(quotes) >= cfg["max_snippets_per_topic"]:
                    break
            if len(quotes) >= cfg["max_snippets_per_topic"]:
                break
        if quotes:
            out[topic] = quotes
    return out


# ------------------------------------------------------------------ one site, with a cache

def _signature(cfg: dict) -> str:
    """Everything that decides WHAT counts as evidence. Change any of it and old cached results are not reused."""
    keys = ("topics", "needs_context", "context_words", "off_topic_words", "negations", "negation_window_words",
            "noise_words", "snippet_chars", "max_snippets_per_topic")
    return hashlib.sha1(json.dumps({k: cfg.get(k) for k in keys}, sort_keys=True).encode()).hexdigest()[:10]


def _cache_file(url: str, cfg: dict | None = None) -> Path:
    base = Path(os.environ.get("FORKCASTER_CACHE_DIR") or Path(tempfile.gettempdir()) / "forkcaster_evidence")
    base.mkdir(parents=True, exist_ok=True)
    return base / (hashlib.sha1((url + _signature(cfg or config())).encode()).hexdigest() + ".json")


def scan_site(url: str, cfg: dict | None = None) -> dict:
    """{"url", "pages": [...], "evidence": {topic: [{"quote", "url"}]}, "error": str|None}"""
    cfg = cfg or config()
    cache = _cache_file(url, cfg)
    if cache.is_file():
        try:
            saved = json.loads(cache.read_text())
            hours = cfg["fetch"]["error_cache_ttl_hours"] if saved["result"].get("error") else cfg["fetch"]["cache_ttl_hours"]
            if time.time() - saved["at"] < hours * 3600:      # a site that failed is not retried for a while
                return saved["result"]
        except (ValueError, KeyError):
            pass
    result = {"url": url, "pages": [], "evidence": {}, "about": "", "error": None}
    try:
        if not allowed_by_robots(url, cfg):
            raise FetchError("robots.txt asks not to fetch")
        html, final = http_get(url, cfg)
        text, links = read_page(html)
        result["about"] = page_description(html)
        texts = [(final, text)]
        for extra in related_pages(final, links, cfg)[:cfg["fetch"]["max_pages_per_site"] - 1]:
            try:
                if allowed_by_robots(extra, cfg):
                    page, _ = http_get(extra, cfg)
                    texts.append((extra, read_page(page)[0]))
            except FetchError:
                continue
        result["pages"] = [u for u, _ in texts]
        for page_url, page_text in texts:
            for topic, quotes in find_evidence(page_text, cfg).items():
                have = result["evidence"].setdefault(topic, [])
                for q in quotes:
                    if len(have) < cfg["max_snippets_per_topic"]:
                        have.append({"quote": q, "url": page_url})
    except FetchError as exc:
        result["error"] = str(exc)
    except Exception as exc:                      # a parsing bug or odd page must cost one site, not the whole plan
        result["error"] = f"unreadable ({type(exc).__name__})"
    _write_cache(cache, result)
    return result


def _write_cache(cache: Path, result: dict) -> None:
    try:
        cache.write_text(json.dumps({"at": time.time(), "result": result}))
    except OSError:
        pass                                      # no cache is fine


# ------------------------------------------------------------------ searching a site for one dish or word

GENERIC_NAME_WORDS = {"restaurant", "bar", "cafe", "kitchen", "house", "grill", "the", "and", "pizza", "sushi", "ramen", "coffee", "shop", "bistro"}


def _fold(text: str) -> str:
    """Lower case without accents (jalapeño -> jalapeno), the same length as the original so offsets still match."""
    return "".join(unicodedata.normalize("NFKD", c)[0] for c in text.lower())


def _page_texts(url: str, cfg: dict) -> tuple[list[tuple[str, str]], str | None]:
    """The text of a site's homepage and up to two menu or events pages, cached for the usual time."""
    cache = _cache_file(url + "#text", cfg)
    if cache.is_file():
        try:
            saved = json.loads(cache.read_text())
            hours = cfg["fetch"]["error_cache_ttl_hours"] if saved["result"].get("error") else cfg["fetch"]["cache_ttl_hours"]
            if time.time() - saved["at"] < hours * 3600:
                return [tuple(p) for p in saved["result"]["pages"]], saved["result"].get("error")
        except (ValueError, KeyError):
            pass
    texts: list[tuple[str, str]] = []
    error = None
    try:
        if not allowed_by_robots(url, cfg):
            raise FetchError("robots.txt asks not to fetch")
        html, final = http_get(url, cfg)
        text, links = read_page(html)
        texts.append((final, text))
        for extra in related_pages(final, links, cfg)[:cfg["fetch"]["max_pages_per_site"] - 1]:
            try:
                if allowed_by_robots(extra, cfg):
                    page, _ = http_get(extra, cfg)
                    texts.append((extra, read_page(page)[0]))
            except FetchError:
                continue
    except FetchError as exc:
        error = str(exc)
    except Exception as exc:
        error = f"unreadable ({type(exc).__name__})"
    _write_cache(cache, {"pages": texts, "error": error})
    return texts, error


def search_site(url: str, terms: list[str], cfg: dict | None = None) -> dict:
    """Where a site's own pages mention each term (a dish, an ingredient): a line or sentence that holds ALL the words of
    the term, ignoring accents and case. {"url", "pages", "matches": {term: [{"quote", "url"}]}, "error"}.
    No match means the term is not on the pages read, which is not the same as the restaurant not serving it."""
    cfg = cfg or config()
    texts, error = _page_texts(url, cfg)
    out = {"url": url, "pages": [u for u, _ in texts], "matches": {}, "error": error}
    for term in terms:
        words = [w for w in re.findall(r"[a-z0-9]+", _fold(term)) if w]
        if not words:
            continue
        pats = [re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?:s|es)?(?![a-z0-9])") for w in words]
        quotes: list[dict] = []
        for page_url, text in texts:
            folded = _fold(text)
            pos = 0
            for block in re.split(r"(?<=[.!?])\s+|\n+", text):
                start = text.find(block, pos)
                pos = start + len(block) if start >= 0 else pos
                if start < 0 or not block.strip():
                    continue
                if all(p.search(folded[start:start + len(block)]) for p in pats):
                    quote = " ".join(block.split())
                    if len(quote) > 230:
                        m = pats[0].search(folded[start:start + len(block)])
                        quote = _whole_words(text, max(0, start + m.start() - 90), min(len(text), start + m.end() + 90))
                    if quote and not any(quote == q["quote"] for q in quotes):
                        quotes.append({"quote": quote, "url": page_url})
                if len(quotes) >= 2:
                    break
            if len(quotes) >= 2:
                break
        if quotes:
            out["matches"][term] = quotes
    return out


def search_many(urls: dict[str, str], terms: list[str], cfg: dict | None = None) -> dict[str, dict]:
    """id -> search_site result for several sites at once, under the same time budget as scan_many."""
    cfg = cfg or config()
    items = list(urls.items())[:cfg["fetch"]["max_sites_per_run"]]
    if not items:
        return {}
    pool = ThreadPoolExecutor(max_workers=len(items))
    futures = {k: pool.submit(search_site, url, terms, cfg) for k, url in items}
    wait(list(futures.values()), timeout=cfg["fetch"].get("run_budget_s", 40))
    pool.shutdown(wait=False, cancel_futures=True)
    out = {}
    for k, url in items:
        fut = futures[k]
        try:
            out[k] = fut.result(timeout=0) if fut.done() else {"url": url, "pages": [], "matches": {}, "error": "timed out"}
        except Exception as exc:
            out[k] = {"url": url, "pages": [], "matches": {}, "error": f"unreadable ({type(exc).__name__})"}
    return out


def scan_many(urls: dict[str, str], cfg: dict | None = None) -> dict[str, dict]:
    """id -> result, fetching sites in parallel. All sites share a time budget: a site still loading when it runs out is
    reported as timed out (and remembered for a while) so one slow restaurant website cannot hold up or break a plan."""
    cfg = cfg or config()
    items = list(urls.items())[:cfg["fetch"]["max_sites_per_run"]]
    if not items:
        return {}
    budget = cfg["fetch"].get("run_budget_s", 40)
    pool = ThreadPoolExecutor(max_workers=len(items))
    futures = {k: pool.submit(scan_site, url, cfg) for k, url in items}
    wait(list(futures.values()), timeout=budget)
    pool.shutdown(wait=False, cancel_futures=True)
    out = {}
    for k, url in items:
        fut = futures[k]
        try:
            out[k] = fut.result(timeout=0) if fut.done() else None
        except Exception as exc:
            out[k] = {"url": url, "pages": [], "evidence": {}, "about": "", "error": f"unreadable ({type(exc).__name__})"}
        if out[k] is None:
            out[k] = {"url": url, "pages": [], "evidence": {}, "about": "", "error": "timed out"}
            _write_cache(_cache_file(url, cfg), out[k])            # the next call does not wait for it again
    return out
