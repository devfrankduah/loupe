"""Whether a URL someone gave loupe is one it can fetch, checked the same way wherever a URL comes in."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

# RFC 9110 asks every sender and recipient to handle URLs of at least 8000 octets, so a site may refuse a longer one
# and none has to take it.
MAX_URL_CHARACTERS: Final[int] = 8000


def url_problem(url: str) -> str | None:
    """Why url isn't a page loupe can fetch, as a sentence that names it, or None for an http(s) URL with a host.

    A space or a control character anywhere in it makes it invalid. A browser refuses one in the host, and one in the
    path most often means two URLs ran together, which, fetched as one, would ask a site for a page that isn't there.
    A URL longer than MAX_URL_CHARACTERS is refused without being repeated back.
    Only URLs a person or an agent gives are checked: a page's own links and redirects are a browser's to resolve.
    """
    if len(url) > MAX_URL_CHARACTERS:
        return (
            f"That URL isn't one loupe fetches: it's {len(url)} characters long, and loupe takes "
            f"{MAX_URL_CHARACTERS} at most"
        )
    if any(character.isspace() or not character.isprintable() for character in url):
        return (
            f"{url!r} isn't a valid URL: it has a space or a control character in it. Write a space in a path as %20, "
            "and give each URL on its own"
        )
    try:
        parts = urlsplit(url)
        # Reading the port is what checks that it's a number in range.
        _ = parts.port
    except ValueError:
        return f"{url!r} isn't a valid URL"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"{url!r} isn't an http(s) URL with a host"
    return None
