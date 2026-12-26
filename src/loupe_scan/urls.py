"""Whether a URL someone gave loupe is one it can fetch, checked the same way wherever a URL comes in, and how a URL
is written out with its secrets taken out."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote, unquote_plus, urlsplit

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
    if len(hosts_in(url)) != 1:
        return (
            f"{redact_url(url)!r} has a host that not every client reads the same way: write it in ASCII, "
            "without a backslash or a percent sign"
        )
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


# A domain name in ASCII, or an IPv4 address, which matches the same way. Each label is unambiguous where the next
# starts, so matching is linear.
_DOMAIN: Final[re.Pattern[str]] = re.compile(
    r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)


# What a host's name can hold, which is more than a domain's: some have an underscore.
_HOST: Final[re.Pattern[str]] = re.compile(r"[a-z0-9._-]+")
# DNS takes no longer name, and writing one in ASCII takes time in step with the square of its length.
_LONGEST_HOST: Final[int] = 253


def _ascii_host(name: str) -> str | None:
    """name in lower case and ASCII, as IDNA writes a name in another script, without a trailing dot, or None when
    it can't be written so."""
    try:
        return name.strip().lower().rstrip(".").encode("idna").decode("ascii")
    except UnicodeError:
        return None


def _browser_host(name: str) -> str:
    """name as _ascii_host gives it, by the standard browsers and requests go by. It keeps letters the older one, which
    Python's codec follows, writes as others, such as "\u00df" as "ss", and knows the characters added to Unicode since."""
    # A letter at a time, as str.lower gives a Greek name's last sigma another form.
    lowered = "".join(letter.lower() for letter in unicodedata.normalize("NFKC", name))
    labels = re.split("[.\u3002]", unicodedata.normalize("NFC", lowered).rstrip("."))
    return ".".join(label if label.isascii() else f"xn--{label.encode('punycode').decode('ascii')}" for label in labels)


# An address as a browser reads one: any slashes after the scheme, either way round, then a host that a backslash ends
# as a slash does.
_BROWSER_AUTHORITY: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9+.-]*:[\\/]*([^\\/?#]*)", re.IGNORECASE)


def hosts_in(url: str) -> frozenset[str]:
    """Every host a client could take url to name, in ASCII: one for a URL written plainly, and none for one without.

    Clients differ on a backslash, which ends the host in a browser and is part of a user name to urllib.parse, on a
    %-encoded letter, and on names in other scripts. A rule about hosts has to hold for each of them, as loupe can't
    tell which reading the one that connects goes by."""
    names: list[str] = []
    try:
        names.append(urlsplit(url).hostname or "")
    except ValueError:
        pass
    browser = _BROWSER_AUTHORITY.match(url)
    if browser is not None:
        host = re.sub(r":[0-9]*\Z", "", browser[1].rpartition("@")[2])
        names.append(host.strip("[]") if host.startswith("[") else unquote(host))
    hosts: set[str | None] = set()
    for name in names:
        hosts |= {name.lower()} if len(name) > _LONGEST_HOST else {_ascii_host(name), _browser_host(name)}
    return frozenset(host for host in hosts if host)


def domain_name(value: str) -> str:
    """value, a domain such as example.com an operator gave, as DomainPolicy matches it. Raises ValueError for anything
    else, such as a URL, a port or a wildcard."""
    name = _ascii_host(value)
    if name is None or not _DOMAIN.fullmatch(name):
        raise ValueError(
            f"{value[:200]!r} isn't a domain such as example.com: give the name alone, without a scheme, a port, a "
            "path or a wildcard, and it covers every subdomain too"
        )
    return name


@dataclass(frozen=True)
class DomainPolicy:
    """Which hosts whoever runs loupe mcp lets it fetch, given as domains, each covering its subdomains.

    With allowed, only hosts under one of them are fetched. A host under one of denied never is, even if it's under
    an allowed domain too. Both empty, the default, lets loupe fetch any host.
    """

    allowed: tuple[str, ...] = ()
    denied: tuple[str, ...] = ()

    def refusal(self, url: str) -> str | None:
        """Why url's host isn't one to fetch, naming the option that says so, or None when it is."""
        if not self.allowed and not self.denied:
            return None
        hosts = hosts_in(url)
        if any(len(host) > _LONGEST_HOST for host in hosts):
            return "its host is longer than a host's name can be"
        if any(_under(host, domain) for host in hosts for domain in self.denied):
            return "its host is under a domain this server was told not to fetch (--deny-domain)"
        if self.allowed and not (hosts and all(self._allows(host) for host in hosts)):
            return "its host isn't under a domain this server was told to fetch (--allow-domain)"
        return None

    def _allows(self, host: str) -> bool:
        # A character no host holds, such as an encoded slash, could end the host sooner for some client.
        return _HOST.fullmatch(host) is not None and any(_under(host, domain) for domain in self.allowed)


def _under(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")
