"""What came with a page that changes what a browser shows of it: its response headers and its encoding.

loupe fetches a page and gives its browser the HTML, which then shows it as though the site had sent no header at all.
A policy that turns a stylesheet off, a refresh to another page or a type that has the page read as XML would hide text
from everyone but loupe, so the browser gets those too, and a markup scan asks for a browser when it meets one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from loupe_scan.page_encoding import UTF_8, XHTML_TYPE

# Each can keep a browser from loading or applying a stylesheet, or from running a script.
_POLICIES: Final[frozenset[str]] = frozenset(
    {"content-security-policy", "cross-origin-embedder-policy", "document-isolation-policy", "integrity-policy"}
)
# The language is what :lang() goes by where the HTML gives none.
_REPLAYED: Final[frozenset[str]] = _POLICIES | {"content-language", "refresh"}
# A refresh's delay, in seconds, and the address after it. One that names no address loads the same page again.
_REFRESH: Final[re.Pattern[str]] = re.compile(r"\s*([0-9]*)(?:\.[0-9.]*)?\s*[;,\s]\s*\S")
# A page that moves on later than this has been read by the time it does.
_MAX_REFRESH_SECONDS: Final[int] = 5


def moves_on(refresh: str) -> bool:
    """True for a refresh, a header's value or a <meta> tag's, that goes to an address before a reader is done."""
    # The pattern tries each run of white space in many ways, and a header can hold a long one.
    match = _REFRESH.match(" ".join(refresh.split()))
    return match is not None and int(match.group(1)[:9] or 0) <= _MAX_REFRESH_SECONDS


def _values(headers: Iterable[tuple[str, str]]) -> dict[str, str]:
    """headers by lowercase name, those sent more than once joined with commas, as a browser joins them."""
    found: dict[str, str] = {}
    for name, value in headers:
        key = name.strip().lower()
        found[key] = f"{found[key]}, {value}" if key in found else value
    return found


def _is_xhtml(values: dict[str, str]) -> bool:
    return values.get("content-type", "").partition(";")[0].strip().lower() == XHTML_TYPE


def _runs_no_scripts(policies: str) -> bool:
    """True for a Content-Security-Policy, or several with commas between, that has a browser run no script at all."""
    directives = [directive.lower().split() for policy in policies.split(",") for directive in policy.split(";")]
    return any(words and words[0] == "sandbox" and "allow-scripts" not in words for words in directives)


@dataclass(frozen=True)
class Sent:
    """What came with a page's HTML, as far as it's known."""

    headers: tuple[tuple[str, str], ...] = ()
    # As browsers name it.
    encoding: str = UTF_8
    # The page as it came, kept when it isn't in UTF-8, so that a browser can read the very same bytes.
    body: bytes | None = None


NOTHING_SENT: Final[Sent] = Sent()


class PageHeaders:
    """What the headers a page came with mean for how a browser shows it."""

    def __init__(self, headers: Iterable[tuple[str, str]] = ()) -> None:
        values = _values(headers)
        # The page is read as XML, where a tag, a comment or a character can mean something else than in HTML.
        self.xhtml = _is_xhtml(values)
        self.moves_on = moves_on(values.get("refresh", ""))
        self.has_policy = not _POLICIES.isdisjoint(values)
        # Not even loupe's own checks: a browser runs no timer or callback on such a page.
        self.runs_no_scripts = _runs_no_scripts(values.get("content-security-policy", ""))
        self.has_language = bool(values.get("content-language", "").strip())
        self._replayed = {name: value for name, value in values.items() if name in _REPLAYED}

    def for_browser(self, encoding: str = UTF_8) -> dict[str, str]:
        """The headers to give a browser with the page's HTML in encoding."""
        media_type = XHTML_TYPE if self.xhtml else "text/html"
        return {**self._replayed, "content-type": f"{media_type}; charset={encoding}"}
