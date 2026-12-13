"""--sitemap: the pages a site's sitemap lists on its own host, for loupe to scan one at a time.

A sitemap is XML, a <urlset> of pages or a <sitemapindex> of further sitemaps, or plain text with one URL a line, as
https://www.sitemaps.org/protocol.html describes. An index is followed one level down, as the protocol allows.
"""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from loupe_scan.urls import url_problem

DEFAULT_SITEMAP_LIMIT: Final[int] = 50
# Sitemap files read in one run, an index and the sitemaps it lists counted together, so an index of thousands of
# sitemaps costs a bounded number of requests.
MAX_SITEMAP_FILES: Final[int] = 20


class SitemapError(ValueError):
    """A sitemap loupe can't read: not XML or text it understands. The message says why, in words that follow
    "the sitemap"."""


@dataclass(frozen=True)
class SitemapPages:
    """The pages to scan, and what was left out on the way."""

    pages: tuple[str, ...]
    # Pages on the sitemap's host that the limit left out, and whether sitemaps were left unread, so there may be more.
    over_limit: int
    unread_sitemaps: int
    # Entries for another host, or that aren't URLs loupe would request.
    other_hosts: int
    not_urls: int


class _NoDocumentType(ElementTree.TreeBuilder):
    """Builds the tree as ElementTree does, and refuses a document type as soon as the parser reaches one."""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise SitemapError("declares a document type, which a sitemap has no use for")


def _local_name(tag: str) -> str:
    """An element's name without its namespace, so <urlset> reads the same in the sitemaps namespace or none."""
    return tag.rsplit("}", 1)[-1]


def read_sitemap(body: bytes) -> tuple[list[str], list[str]]:
    """The page URLs and the further sitemap URLs body lists, in order. Raises SitemapError for one loupe can't read.

    A sitemap has no use for a document type, so the parser refuses one where it starts, before any entity declared
    in it can expand: entities are how XML is made to expand without end. The parser does it, not a search of the
    bytes, as it reads the document in whatever encoding it detects: in UTF-16, the bytes don't spell <!DOCTYPE.
    """
    text = body.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not text.startswith(b"<"):
        lines = (line.strip() for line in body.decode("utf-8", errors="replace").splitlines())
        return [line for line in lines if line], []
    try:
        root = ElementTree.fromstring(text, parser=ElementTree.XMLParser(target=_NoDocumentType()))
    except ElementTree.ParseError:
        raise SitemapError("isn't well-formed XML") from None
    kind = _local_name(root.tag)
    if kind not in ("urlset", "sitemapindex"):
        raise SitemapError(f"isn't a sitemap: its root element is <{kind[:40]}>, not <urlset> or <sitemapindex>")
    entry = "url" if kind == "urlset" else "sitemap"
    found = [
        (location.text or "").strip()
        for element in root
        if _local_name(element.tag) == entry
        for location in element
        if _local_name(location.tag) == "loc"
    ]
    return (found, []) if kind == "urlset" else ([], found)


def _site(url: str) -> tuple[str, int] | None:
    """url's host and port, or None when it isn't a web URL."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    return parts.hostname.lower(), port


def sitemap_pages(fetch: Callable[[str], bytes], url: str, limit: int = DEFAULT_SITEMAP_LIMIT) -> SitemapPages:
    """Up to limit pages the sitemap at url lists on its own host, each once, in the order listed.

    fetch reads a sitemap file, raising for one it can't, and every sitemap fetched is on url's host too. Raises
    SitemapError for a sitemap loupe can't read, and whatever fetch raises.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    home = _site(url)
    if home is None or url_problem(url) is not None:
        raise SitemapError("isn't at an http(s) URL")
    queue = [url]
    seen: set[str] = set()
    pages: list[str] = []
    over_limit = other_hosts = not_urls = 0
    read = 0
    while queue and read < MAX_SITEMAP_FILES and len(pages) < limit:
        current = queue.pop(0)
        listed, sitemaps = read_sitemap(fetch(current))
        read += 1
        # The protocol lets an index list sitemaps, not further indexes, so only the first file's are followed.
        for location in sitemaps if current == url else []:
            if _site(location) != home or url_problem(location) is not None:
                other_hosts += 1
            elif location not in queue:
                queue.append(location)
        for location in listed:
            if url_problem(location) is not None or _site(location) is None:
                not_urls += 1
            elif _site(location) != home:
                other_hosts += 1
            elif location not in seen:
                seen.add(location)
                if len(pages) < limit:
                    pages.append(location)
                else:
                    over_limit += 1
    return SitemapPages(tuple(pages), over_limit, len(queue), other_hosts, not_urls)
