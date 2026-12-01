"""Check a diff, and any loupe results files, for credentials and private details before a push.

Usage: python scripts/scan_for_secrets.py DIFF [RESULTS_JSON ...]

For example, from the repository's root, with the variables below set:

    git diff origin/main > /tmp/outgoing.diff
    python scripts/scan_for_secrets.py /tmp/outgoing.diff results/*.json

What it looks for comes from the environment, and it never prints or writes
any of it, or any piece of it:

- BRIGHTDATA_API_TOKEN, the Bright Data token
- BRIGHTDATA_BROWSER_WSS, the browser endpoint, with its username, password,
  host, customer id and zone each looked for on their own
- LOUPE_PRIVATE_STRINGS, anything else private, one value per line, such as
  a personal email address
- the path of your home directory

A results file also has its meta findings checked for a per-request value,
such as a CSRF token, that loupe should have replaced with its placeholder.

It prints how many values it checked, and where each hit is, by file and line
or page, never what it found. It exits 1 on any hit, 2 on bad usage, and 0
when everything is clean.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from loupe_scan.scan import PER_REQUEST_PLACEHOLDER, is_per_request_meta

# Shorter values are matched only as whole tokens, so a short zone name can't match ordinary words.
WHOLE_TOKEN_BELOW = 8


@dataclass(frozen=True)
class Secret:
    """A value to look for, and how a hit on it is described. The description never includes the value."""

    value: str
    description: str


def endpoint_pieces(endpoint: str) -> list[str]:
    if not endpoint:
        return []
    parts = urlsplit(endpoint)
    pieces = [endpoint]
    for value in (parts.username, parts.password, parts.hostname):
        if value:
            pieces.append(unquote(value))
    if parts.username:
        pieces.extend(re.findall(r"(?:^|-)(?:customer|zone)-([^-]+)", unquote(parts.username)))
    return [piece for piece in dict.fromkeys(pieces) if piece]


def secrets_from(environment: dict[str, str], home: str) -> list[Secret]:
    endpoint = environment.get("BRIGHTDATA_BROWSER_WSS", "").strip()
    secrets = [Secret(piece, "a piece of BRIGHTDATA_BROWSER_WSS") for piece in endpoint_pieces(endpoint)]
    token = environment.get("BRIGHTDATA_API_TOKEN", "").strip()
    if token:
        secrets.append(Secret(token, "BRIGHTDATA_API_TOKEN"))
    private = [line.strip() for line in environment.get("LOUPE_PRIVATE_STRINGS", "").splitlines()]
    secrets.extend(Secret(value, "a value from LOUPE_PRIVATE_STRINGS") for value in private if value)
    # A home of "/" or "/root" names no one and would match ordinary paths.
    if len(Path(home).parts) >= 3:
        secrets.append(Secret(home, "the home directory's path"))
    unique: dict[str, Secret] = {}
    for secret in secrets:
        unique.setdefault(secret.value, secret)
    return list(unique.values())


def found(value: str, text: str) -> bool:
    if len(value) < WHOLE_TOKEN_BELOW:
        return re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", text) is not None
    return value in text


def hits_in(name: str, text: str, secrets: Sequence[Secret]) -> list[str]:
    return [
        f"{secret.description} on line {number} of {name}"
        for number, line in enumerate(text.splitlines(), start=1)
        for secret in secrets
        if found(secret.value, line)
    ]


def per_request_hits(name: str, text: str) -> tuple[list[str], int, int]:
    """Hits for per-request meta values left in a results file, with how many meta findings were checked and already removed."""
    document = json.loads(text)
    pages = document["pages"] if isinstance(document, dict) else document
    hits: list[str] = []
    checked = removed = 0
    for page in pages:
        for finding in page.get("findings", []):
            if finding.get("kind") != "meta":
                continue
            checked += 1
            key = str(finding.get("detail", "")).partition("=")[2]
            value = str(finding.get("text", ""))
            if value == PER_REQUEST_PLACEHOLDER:
                removed += 1
            elif is_per_request_meta(key, value):
                hits.append(f"a per-request meta value ({key}) on {page.get('url', 'a page')} in {name}")
    return hits, checked, removed


def main(argv: Sequence[str]) -> int:
    if not argv:
        print("usage: scan_for_secrets.py DIFF [RESULTS_JSON ...]", file=sys.stderr)
        return 2
    secrets = secrets_from(dict(os.environ), str(Path.home()))
    diff_name, results = argv[0], argv[1:]
    diff = Path(diff_name).read_text(encoding="utf-8", errors="replace")
    hits = hits_in(diff_name, diff, secrets)
    checked = removed = 0
    for name in results:
        text = Path(name).read_text(encoding="utf-8")
        hits.extend(hits_in(name, text, secrets))
        meta_hits, meta_checked, meta_removed = per_request_hits(name, text)
        hits.extend(meta_hits)
        checked += meta_checked
        removed += meta_removed
    print(f"values checked: {len(secrets)}; diff bytes: {len(diff.encode('utf-8'))}; results files: {len(results)}")
    print(f"meta findings checked: {checked}, per-request values already removed: {removed}")
    for hit in hits:
        print(f"hit: {hit}")
    print(f"hits: {len(hits)}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
