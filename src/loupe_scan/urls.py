"""Whether a URL someone gave loupe is one it can fetch, checked the same way wherever a URL comes in, and how a URL
is written out with its secrets taken out."""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import unquote_plus, urlsplit

# RFC 9110 asks every sender and recipient to handle URLs of at least 8000 octets, so a site may refuse a longer one
# and none has to take it.
MAX_URL_CHARACTERS: Final[int] = 8000


def url_problem(url: str) -> str | None:
    """Why url isn't a page loupe can fetch, as a sentence that names it, or None for an http(s) URL with a host.

    A space or a control character anywhere in it makes it invalid. A browser refuses one in the host, and one in the
    path most often means two URLs ran together, which, fetched as one, would ask a site for a page that isn't there.
    A URL longer than MAX_URL_CHARACTERS is refused without being repeated back, and any other is repeated with its
    secrets replaced, as redact_url does, since the message may be printed or logged.
    Only URLs a person or an agent gives are checked: a page's own links and redirects are a browser's to resolve.
    """
    if len(url) > MAX_URL_CHARACTERS:
        return (
            f"That URL isn't one loupe fetches: it's {len(url)} characters long, and loupe takes "
            f"{MAX_URL_CHARACTERS} at most"
        )
    if any(character.isspace() or not character.isprintable() for character in url):
        return (
            f"{redact_url(url)!r} isn't a valid URL: it has a space or a control character in it. Write a space in a path as %20, "
            "and give each URL on its own"
        )
    try:
        parts = urlsplit(url)
        # Reading the port is what checks that it's a number in range.
        _ = parts.port
    except ValueError:
        return f"{redact_url(url)!r} isn't a valid URL"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"{redact_url(url)!r} isn't an http(s) URL with a host"
    return None


# What every output loupe writes puts in place of a user name and password in a URL, and of a secret parameter's
# value. Letters only, so a URL holding it still parses, which a bracket in the host doesn't on Python 3.11 and later.
REDACTED: Final[str] = "REDACTED"
# A parameter whose name, split into words, has one of these words holds a secret.
_SECRET_WORDS: Final[frozenset[str]] = frozenset(
    {
        "apikey",
        "auth",
        "authorization",
        "credential",
        "credentials",
        "jwt",
        "key",
        "otp",
        "pass",
        "passphrase",
        "passwd",
        "password",
        "pwd",
        "secret",
        "session",
        "sid",
        "sig",
        "signature",
        "token",
    }
)
# A parameter whose name, in lower case without its separators, has one of these in it holds a secret too, such as
# access_token, PHPSESSID or authkey. "auth" and "key" alone aren't here, as author and keyword aren't secrets.
_SECRET_PARTS: Final[tuple[str, ...]] = (
    "accesskey",
    "apikey",
    "authkey",
    "credential",
    "passw",
    "privatekey",
    "secret",
    "sessid",
    "session",
    "signature",
    "token",
)
_WORD: Final[re.Pattern[str]] = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")
# A scheme is at most 32 characters here, so finding URLs in text stays linear in its length. A URL runs to the next
# space: url_problem lets a quote or an angle bracket through, and a secret after one mustn't be left out.
_URL_IN_TEXT: Final[re.Pattern[str]] = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]{0,31}://\S+")
# Punctuation that ends a sentence or closes a bracket or quote around a URL, and isn't taken as part of it.
_AFTER_URL: Final[str] = ".,;:!?)]}'\">"


def _secret_name(name: str) -> bool:
    words = {word.lower() for word in _WORD.findall(name)}
    squashed = re.sub(r"[^a-z0-9]", "", name.lower())
    return not words.isdisjoint(_SECRET_WORDS) or any(part in squashed for part in _SECRET_PARTS)


def _without_secret_values(text: str) -> str:
    """text, a query, a fragment or a path, with the value of each name=value whose name marks a secret replaced."""
    pieces = re.split(r"([&;])", text)
    for index in range(0, len(pieces), 2):
        name, equals, value = pieces[index].partition("=")
        if equals and value and _secret_name(unquote_plus(name)):
            pieces[index] = f"{name}={REDACTED}"
    return "".join(pieces)


def redact_url(url: str) -> str:
    """url with any user name and password, and the value of any parameter named like a secret, replaced by REDACTED.

    A parameter is named like a secret when its name has a word such as token, key, sig, auth, session or password
    in it, in its query, its fragment (where OAuth puts an access token) or its path (where a Java server puts a
    session id after a semicolon). Everything else stays as written. A secret written into a path segment of its own,
    as some webhook URLs have it, isn't recognised.
    """
    scheme, separator, rest = url.partition("://")
    if not separator:
        scheme, rest = "", url
    authority_end = next((index for index, character in enumerate(rest) if character in "/?#"), len(rest))
    authority, rest = rest[:authority_end], rest[authority_end:]
    if separator and "@" in authority:
        authority = f"{REDACTED}@{authority.rpartition('@')[2]}"
    rest, hash_sign, fragment = rest.partition("#")
    path, question_mark, query = rest.partition("?")
    redacted = (
        f"{_without_secret_values(path)}{question_mark}{_without_secret_values(query)}"
        f"{hash_sign}{_without_secret_values(fragment)}"
    )
    return f"{scheme}{separator}{authority}{redacted}"


def redact_urls(text: str) -> str:
    """text with redact_url applied to every URL in it, as loupe does to everything it prints, saves or logs."""

    def redacted(match: re.Match[str]) -> str:
        url = match[0]
        kept = len(url.rstrip(_AFTER_URL))
        return redact_url(url[:kept]) + url[kept:]

    return _URL_IN_TEXT.sub(redacted, text)
