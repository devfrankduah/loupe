"""Baselines: the findings a scan has already reported, kept as fingerprints so a later scan can count only new ones.

A baseline file holds a SHA-256 fingerprint of each finding and never the hidden text itself, so a hidden instruction
can't travel into a repository through it and reach whoever, or whatever, reads the repository. docs/baselines.md
describes the file.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from loupe_scan._version import __version__
from loupe_scan.output_files import write_text_file
from loupe_scan.report import PageReport
from loupe_scan.scan import Finding, ScanMode, normalize_whitespace
from loupe_scan.urls import redact_url

# The baseline format's version. A fingerprint made another way would match nothing, so changing how fingerprints
# are made means a new version, and loupe refuses a file of a version it doesn't know.
BASELINE_VERSION: Final[int] = 1
_FINGERPRINT: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
# A baseline holds a fingerprint and a count for each finding, about 75 bytes each, so this leaves room for some 900,000
# findings, and a path that names something without end, such as /dev/zero, can't fill memory.
MAX_BASELINE_BYTES: Final[int] = 64 * 1024 * 1024


class BaselineError(ValueError):
    """A baseline file couldn't be read or isn't one loupe wrote. The message says why."""


@dataclass(frozen=True)
class PageBaseline:
    """One page's recorded findings: how many times each fingerprint turned up, and how the page was scanned."""

    mode: ScanMode
    fingerprints: Mapping[str, int]


@dataclass(frozen=True)
class Baseline:
    pages: Mapping[str, PageBaseline]


def fingerprint(finding: Finding) -> str:
    """A finding's fingerprint: SHA-256 over what it is, never where.

    Its kind, the element's tag and its text with runs of whitespace made one space go in. Its line and its detail,
    such as which CSS property hid it, stay out, since an edit elsewhere on the page or to the stylesheet moves
    those without changing the text a reader can't see.
    """
    material = "\0".join(
        (
            f"loupe-baseline-{BASELINE_VERSION}",
            finding.kind.value,
            finding.tag.lower(),
            normalize_whitespace(finding.text),
        )
    )
    # surrogatepass lets a lone surrogate from a page's script through, and changes nothing for any other text.
    return hashlib.sha256(material.encode("utf-8", errors="surrogatepass")).hexdigest()


def baseline_document(pages: Sequence[PageReport]) -> dict[str, object]:
    """The baseline file's contents for pages, all scanned in full: each page's fingerprints and how many of each."""
    recorded: dict[str, object] = {}
    for page in pages:
        counts = Counter(fingerprint(item.finding) for item in page.findings)
        recorded[redact_url(page.url)] = {"scan_mode": page.mode.value, "findings": dict(sorted(counts.items()))}
    return {"loupe_baseline": BASELINE_VERSION, "loupe_version": __version__, "pages": recorded}


def write_baseline(path: Path, pages: Sequence[PageReport]) -> None:
    """Write the baseline for pages to path. Raises OSError when it can't be written."""
    write_text_file(path, json.dumps(baseline_document(pages), indent=2) + "\n")


def _baseline_bytes(path: Path) -> bytes:
    """The bytes of the regular file at path. Raises OSError, or BaselineError for anything else or a file too large.

    A baseline path often names a file in a pull request's checkout, which the pull request can make a link to a
    device or a named pipe. It's opened without waiting, so a named pipe nothing writes to is refused, not waited on.
    """
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise BaselineError(f"could not read {path}: it isn't a regular file")
        data = file.read(MAX_BASELINE_BYTES + 1)
    if len(data) > MAX_BASELINE_BYTES:
        raise BaselineError(f"could not read {path}: it's larger than {MAX_BASELINE_BYTES // (1024 * 1024)} MiB")
    return data


def load_baseline(path: Path) -> Baseline:
    """The baseline in the file at path. Raises BaselineError, saying why, for one loupe can't use."""
    try:
        document = json.loads(_baseline_bytes(path).decode("utf-8"))
    except OSError as error:
        raise BaselineError(f"could not read {path}: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise BaselineError(f"could not read {path}: it isn't UTF-8 text") from None
    except json.JSONDecodeError as error:
        raise BaselineError(f"{path} isn't JSON: {error}") from None
    if not isinstance(document, dict) or "loupe_baseline" not in document:
        raise BaselineError(f"{path} isn't a loupe baseline: write one with loupe baseline")
    if document["loupe_baseline"] != BASELINE_VERSION:
        raise BaselineError(
            f"{path} is a baseline of version {document['loupe_baseline']!r}, and this loupe reads version "
            f"{BASELINE_VERSION}: write it again with loupe baseline"
        )
    pages = document.get("pages")
    if not isinstance(pages, dict):
        raise BaselineError(f"{path}: pages must be an object")
    # A baseline written before loupe replaced a URL's secrets still matches, as its URLs are read the same way.
    return Baseline(
        {redact_url(url): _page_baseline(redact_url(url), recorded, path) for url, recorded in pages.items()}
    )


def _page_baseline(url: str, recorded: object, path: Path) -> PageBaseline:
    where = f"{path}: the page {url!r}"
    if not isinstance(recorded, dict):
        raise BaselineError(f"{where} must be an object")
    mode = recorded.get("scan_mode")
    if mode not in {item.value for item in ScanMode}:
        raise BaselineError(f"{where} needs a scan_mode of 'static' or 'rendered'")
    fingerprints = recorded.get("findings")
    if not isinstance(fingerprints, dict):
        raise BaselineError(f"{where} needs findings, an object of fingerprints")
    for key, count in fingerprints.items():
        if not _FINGERPRINT.fullmatch(key):
            raise BaselineError(f"{where} has a fingerprint that isn't 64 hexadecimal digits")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise BaselineError(f"{where} has a fingerprint whose count isn't a whole number of 1 or more")
    return PageBaseline(ScanMode(mode), dict(fingerprints))


def apply_baseline(page: PageReport, baseline: Baseline) -> PageReport:
    """page with only its new findings in findings, and how many the baseline already held in known_findings.

    A fingerprint recorded twice covers two findings with it, so a third copy of the same hidden text is new.
    """
    recorded = baseline.pages.get(redact_url(page.url))
    if recorded is None or page.html_error is not None:
        return page
    left = Counter(recorded.fingerprints)
    new = []
    for item in page.findings:
        key = fingerprint(item.finding)
        if left[key] > 0:
            left[key] -= 1
        else:
            new.append(item)
    return dataclasses.replace(page, findings=new, known_findings=len(page.findings) - len(new))


_SCAN_NAMES: Final[dict[ScanMode, str]] = {ScanMode.STATIC: "markup", ScanMode.RENDERED: "rendered"}


def baseline_note(page: PageReport, baseline: Baseline) -> str | None:
    """What to tell the user about checking page against baseline, or None when there's nothing to say."""
    if page.html_error is not None:
        return None
    recorded = baseline.pages.get(redact_url(page.url))
    if recorded is None:
        return f"the baseline has no record of {page.url}, so all its findings count as new"
    if recorded.mode is not page.mode:
        return (
            f"the baseline recorded {page.url} with a {_SCAN_NAMES[recorded.mode]} scan and this is a "
            f"{_SCAN_NAMES[page.mode]} one, so findings only one of them makes count as new"
        )
    return None
