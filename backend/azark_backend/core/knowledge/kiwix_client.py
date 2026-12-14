from __future__ import annotations

import html.parser
import logging
import os
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, List, Optional

import httpx

logger = logging.getLogger("AZARK.Knowledge.Kiwix")

ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class KiwixHostViolationError(RuntimeError):
    """Raised when a non-loopback host is provided for Kiwix."""


def _validate_loopback_url(url: str) -> str:
    """Validates that the URL uses a loopback host and returns the normalized base URL."""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise KiwixHostViolationError("Kiwix URL must use http or https scheme.")
    host = parsed.hostname or ""
    if host not in ALLOWED_LOOPBACK_HOSTS:
        raise KiwixHostViolationError(
            f"Kiwix host '{host}' is not a loopback address. Only 127.0.0.1, localhost, or ::1 are permitted."
        )
    normalized = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return normalized


class _KiwixHtmlToText(html.parser.HTMLParser):
    """Minimal stdlib HTML-to-text parser for Kiwix article snippets."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: List[str] = []
        self._skip_tags = frozenset({"script", "style", "noscript", "head", "title", "meta"})
        self._inside_skip = 0

    def handle_starttag(self, tag: str, attrs: List[tuple[str, Optional[str]]]) -> None:
        if tag in self._skip_tags:
            self._inside_skip += 1
        elif tag in {"br", "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}:
            self._parts.append("\n")
        elif tag == "td":
            self._parts.append("\t")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skip_tags:
            self._inside_skip = max(0, self._inside_skip - 1)
        elif tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._inside_skip == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        text = "".join(self._parts)
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        return text.strip()


@dataclass(frozen=True)
class KiwixBook:
    """Represents a ZIM book indexed by Kiwix."""

    name: str
    title: str
    language: str
    article_count: int
    size_bytes: int
    zim_path: str


@dataclass(frozen=True)
class KiwixSearchResult:
    """Represents a single search hit from Kiwix."""

    title: str
    path: str
    book: str
    snippet: str
    excerpt: Optional[str] = None


@dataclass(frozen=True)
class KiwixHealth:
    """Health check result for Kiwix service."""

    available: bool
    base_url: str
    books: List[KiwixBook]
    error: Optional[str] = None


class KiwixClient:
    """
    Loopback-only Kiwix offline knowledge client.
    Enforces strict host validation to comply with AZK-R01..R22 EgressGuard.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = 10.0,
        max_excerpt_chars: int = 2000,
    ) -> None:
        env_url = base_url or os.getenv("AZARK_KIWIX_URL", "http://127.0.0.1:8090")
        self.base_url = _validate_loopback_url(env_url)
        self.timeout = timeout
        self.max_excerpt_chars = max_excerpt_chars
        self._html_parser = _KiwixHtmlToText()

    def _reset_parser(self) -> None:
        self._html_parser = _KiwixHtmlToText()

    @staticmethod
    def _parse_catalog_xml(raw_xml: str) -> List[KiwixBook]:
        """Parses kiwix-serve Atom/OPDS XML catalog entries into KiwixBook records."""
        import xml.etree.ElementTree as ET

        books: List[KiwixBook] = []
        try:
            root = ET.fromstring(raw_xml)
        except ET.ParseError:
            return books

        def _local(tag: str) -> str:
            return tag.rsplit("}", 1)[-1]

        for elem in root.iter():
            if _local(elem.tag) != "entry":
                continue
            fields: dict[str, str] = {}
            html_href = ""
            for child in elem:
                lname = _local(child.tag)
                if lname == "link":
                    if (child.attrib.get("type") or "").startswith("text/html"):
                        html_href = child.attrib.get("href") or html_href
                elif child.text and lname not in fields:
                    fields[lname] = child.text.strip()
            try:
                article_count = int(fields.get("articleCount") or fields.get("article_count") or 0)
            except ValueError:
                article_count = 0
            try:
                size_bytes = int(fields.get("size") or fields.get("size_bytes") or 0)
            except ValueError:
                size_bytes = 0
            books.append(
                KiwixBook(
                    name=fields.get("name") or fields.get("id") or "",
                    title=fields.get("title") or fields.get("name") or "",
                    language=fields.get("language") or fields.get("lang") or "",
                    article_count=article_count,
                    size_bytes=size_bytes,
                    zim_path=html_href or fields.get("path") or "",
                )
            )
        return books

    @staticmethod
    def _parse_search_html(raw_html: str, default_book: str = "") -> List[dict[str, str]]:
        """Parses kiwix-serve HTML search result list items into normalized hit dicts."""
        from html.parser import HTMLParser

        class _SearchResultParser(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.in_results = False
                self.results_depth = 0
                self.in_li = False
                self.in_a = False
                self.in_cite = False
                self.in_book_title = False
                self.current: dict[str, Any] = {}
                self.hits: List[dict[str, str]] = []

            def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
                attr_map = dict(attrs)
                cls = attr_map.get("class") or ""
                if tag == "div" and "results" in cls.split():
                    self.in_results = True
                    self.results_depth = 1
                    return
                if self.in_results:
                    if tag == "div":
                        self.results_depth += 1
                    if tag == "li":
                        self.in_li = True
                        self.current = {"title": [], "path": "", "snippet": [], "book": []}
                    elif self.in_li and tag == "a" and not self.current.get("path"):
                        self.in_a = True
                        self.current["path"] = attr_map.get("href") or ""
                    elif self.in_li and tag == "cite":
                        self.in_cite = True
                    elif self.in_li and tag == "div" and "book-title" in cls.split():
                        self.in_book_title = True

            def handle_endtag(self, tag: str) -> None:
                if not self.in_results:
                    return
                if tag == "a" and self.in_a:
                    self.in_a = False
                elif tag == "cite" and self.in_cite:
                    self.in_cite = False
                elif tag == "div":
                    if self.in_book_title:
                        self.in_book_title = False
                    self.results_depth -= 1
                    if self.results_depth <= 0:
                        self.in_results = False
                elif tag == "li" and self.in_li:
                    self.in_li = False
                    title = " ".join("".join(self.current.get("title", [])).split())
                    snippet = " ".join("".join(self.current.get("snippet", [])).split())
                    book_raw = " ".join("".join(self.current.get("book", [])).split())
                    book_clean = re.sub(r"^from\s+", "", book_raw, flags=re.IGNORECASE).strip()
                    path = str(self.current.get("path") or "").strip()
                    if path or title:
                        self.hits.append(
                            {
                                "title": title or path,
                                "path": path,
                                "book": book_clean or default_book,
                                "snippet": snippet,
                            }
                        )

            def handle_data(self, data: str) -> None:
                if self.in_a:
                    self.current["title"].append(data)
                elif self.in_cite:
                    self.current["snippet"].append(data)
                elif self.in_book_title:
                    self.current["book"].append(data)

        parser = _SearchResultParser()
        parser.feed(raw_html)
        return parser.hits

    async def health(self) -> KiwixHealth:
        """
        Probes Kiwix catalog endpoint and returns available books.
        Supports both JSON responses and live kiwix-serve Atom XML feeds.
        Never crashes; returns available=False on any failure.
        """
        try:
            async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                response = await client.get(f"{self.base_url}/catalog/v2/entries")
                if response.status_code != 200:
                    response = await client.get(f"{self.base_url}/")
                    if response.status_code != 200:
                        return KiwixHealth(
                            available=False,
                            base_url=self.base_url,
                            books=[],
                            error=f"Kiwix returned status {response.status_code}",
                        )
                raw_text = response.text or ""
                content_type = (response.headers.get("content-type") or "").lower()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            logger.debug("Kiwix health probe failed: %s", exc)
            return KiwixHealth(
                available=False,
                base_url=self.base_url,
                books=[],
                error=str(exc),
            )

        books: List[KiwixBook] = []
        if "json" in content_type or raw_text.lstrip().startswith("{"):
            try:
                data = response.json()
            except ValueError as exc:
                return KiwixHealth(
                    available=False,
                    base_url=self.base_url,
                    books=[],
                    error=str(exc),
                )
            if isinstance(data, dict):
                entries = data.get("entries") or data.get("books") or []
                if isinstance(entries, list):
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        books.append(
                            KiwixBook(
                                name=str(entry.get("name") or entry.get("id") or ""),
                                title=str(entry.get("title") or entry.get("name") or ""),
                                language=str(entry.get("language") or entry.get("lang") or ""),
                                article_count=int(entry.get("article_count") or entry.get("articles") or 0),
                                size_bytes=int(entry.get("size") or entry.get("size_bytes") or 0),
                                zim_path=str(entry.get("path") or entry.get("zim_path") or ""),
                            )
                        )
        elif "xml" in content_type or "<feed" in raw_text or "<entry" in raw_text:
            books = self._parse_catalog_xml(raw_text)

        return KiwixHealth(available=True, base_url=self.base_url, books=books)

    async def search(
        self,
        query: str,
        book: Optional[str] = None,
        limit: int = 5,
        include_excerpt: bool = False,
    ) -> List[KiwixSearchResult]:
        """
        Searches Kiwix for the given query.
        Supports both JSON responses and live kiwix-serve HTML search pages.
        Returns empty list on any failure (fail-closed).
        """
        if not query.strip():
            return []

        params: dict[str, Any] = {"pattern": query, "limit": str(limit)}
        if book:
            params["books.name"] = book
        else:
            params["books.filter.lang"] = "fas" if re.search(r"[\u0600-\u06ff]", query) else "eng"

        try:
            async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                response = await client.get(f"{self.base_url}/search", params=params)
                response.raise_for_status()
                raw_text = response.text or ""
                content_type = (response.headers.get("content-type") or "").lower()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            logger.debug("Kiwix search failed for query=%r: %s", query, exc)
            return []

        hits: List[Any] = []
        if "json" in content_type or raw_text.lstrip().startswith("{"):
            try:
                data = response.json()
            except ValueError:
                return []
            if isinstance(data, dict):
                raw_hits = data.get("hits") or data.get("results") or []
                if isinstance(raw_hits, list):
                    hits = raw_hits
        else:
            hits = self._parse_search_html(raw_text, default_book=book or "")

        results: List[KiwixSearchResult] = []
        for hit in hits[:limit]:
            if not isinstance(hit, dict):
                continue
            title = str(hit.get("title") or hit.get("path") or "")
            path = str(hit.get("path") or hit.get("url") or "")
            hit_book = str(hit.get("book") or hit.get("source") or book or "")
            snippet = str(hit.get("snippet") or hit.get("preview") or "")[:500]

            excerpt: Optional[str] = None
            if include_excerpt and path:
                try:
                    async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                        article_resp = await client.get(f"{self.base_url}{path}")
                        if article_resp.status_code == 200:
                            self._reset_parser()
                            self._html_parser.feed(article_resp.text)
                            full_text = self._html_parser.get_text()
                            if full_text:
                                excerpt = full_text[: self.max_excerpt_chars]
                except (httpx.HTTPError, OSError) as exc:
                    logger.debug("Kiwix excerpt fetch failed for path=%s: %s", path, exc)

            results.append(
                KiwixSearchResult(
                    title=title,
                    path=path,
                    book=hit_book,
                    snippet=snippet,
                    excerpt=excerpt,
                )
            )

        return results


def create_kiwix_client(
    base_url: Optional[str] = None,
    timeout: float = 10.0,
    max_excerpt_chars: int = 2000,
) -> KiwixClient:
    """Factory function for creating a validated KiwixClient instance."""
    return KiwixClient(base_url=base_url, timeout=timeout, max_excerpt_chars=max_excerpt_chars)
