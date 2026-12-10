"""loupe mcp's audit log, one JSON line per tool call, and loupe log summary, which reads it back.

Each line says when a page was fetched, which tool fetched it, from where,
what loupe found and what it did about it: the counts by technique, and
where each piece it took out was. It never holds hidden text, the page's
markdown, or anything else the page wrote, apart from its URL, with any
user name and password in it taken out.

The log is opened for appending, created readable by its owner only, and
each line is flushed to disk before the tool answers. If a line can't be
written, the call fails rather than hand back a page the log doesn't show.
Given a size, the log is rotated before a line would take it past that size:
PATH becomes PATH.1, PATH.1 becomes PATH.2, and so on, and the oldest goes.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Final
from urllib.parse import urlsplit, urlunsplit

from loupe_scan.urls import MAX_URL_CHARACTERS

FORMAT_VERSION: Final[int] = 1
# A line longer than this isn't one loupe wrote, and isn't read into memory whole.
MAX_LINE_CHARACTERS: Final[int] = 1_000_000
# How many pages hiding instructions the text summary lists, most often fetched first.
LISTED_PAGES: Final[int] = 20
# How many rotated logs a log with a size limit keeps, unless told otherwise.
DEFAULT_KEEP: Final[int] = 5
EXIT_OK: Final[int] = 0
EXIT_USAGE: Final[int] = 2
_CREDENTIALS: Final[str] = "[credentials]"
# How the summary names a proxied call's page when the call named none.
NO_URL: Final[str] = "(no URL in the call)"

VERDICTS: Final[dict[str, str]] = {
    "hides-instructions": "hid text worded like instructions to an AI",
    "hides-text": "hid text, none of it worded like instructions",
    "no-hidden-text": "hid nothing loupe found",
    "not-scanned": "couldn't be scanned",
    "no-text": "gave loupe no text to read",
}


class AuditLogError(Exception):
    """The audit log couldn't be opened or written. The message names the file and says why."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def logged_url(url: str) -> str:
    """url as the log keeps it: cut to MAX_URL_CHARACTERS, with any user name and password replaced."""
    url = url[:MAX_URL_CHARACTERS]
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if "@" not in parts.netloc:
        return url
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit(parts._replace(netloc=f"{_CREDENTIALS}@{host}"))


class AuditLog:
    """An open audit log. Lines from tool calls on several threads are written whole, one after another.

    With max_bytes, a line that would take the log past it rotates the log first, keeping keep rotated logs. A log
    holding nothing yet takes a line of any size, so one long line can't make it rotate forever. Several servers can
    share a log: before each line, a server that finds PATH is no longer the file it holds, because another rotated
    it or someone moved or deleted it, opens PATH again.
    """

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] = _now,
        max_bytes: int | None = None,
        keep: int = DEFAULT_KEEP,
    ) -> None:
        if max_bytes is not None and max_bytes < 1:
            raise ValueError(f"max_bytes must be at least 1, not {max_bytes}")
        if keep < 1:
            raise ValueError(f"keep must be at least 1, not {keep}")
        self.path = path
        self._clock = clock
        self._max_bytes = max_bytes
        self._keep = keep
        self._lock = threading.Lock()
        try:
            self._file = self._open()
        except OSError as error:
            raise AuditLogError(f"loupe can't open the audit log {path}: {error.strerror or error}") from None

    def __repr__(self) -> str:
        return f"AuditLog({str(self.path)!r})"

    def rotated(self, number: int) -> Path:
        """Where the log's numberth rotated file is: PATH.1 the newest."""
        return self.path.with_name(f"{self.path.name}.{number}")

    def _open(self) -> IO[str]:
        descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(descriptor, "a", encoding="utf-8")

    def _holds_path(self) -> bool:
        """Whether the file this log writes to is still the one at its path."""
        try:
            on_disk = os.stat(self.path)
        except FileNotFoundError:
            return False
        held = os.fstat(self._file.fileno())
        return (on_disk.st_dev, on_disk.st_ino) == (held.st_dev, held.st_ino)

    def _reopen(self) -> None:
        opened = self._open()
        self._file.close()
        self._file = opened

    def _make_room(self, size: int) -> None:
        """Make sure the log writes to the file at its path, rotated first if size more bytes would take it past
        max_bytes. Called under self._lock. Raises AuditLogError when it can't."""
        try:
            if not self._holds_path():
                self._reopen()
        except OSError as error:
            raise AuditLogError(
                f"loupe can't open the audit log {self.path} again: {error.strerror or error}"
            ) from None
        if self._max_bytes is None:
            return
        try:
            held = os.fstat(self._file.fileno()).st_size
            if held == 0 or held + size <= self._max_bytes:
                return
            # The lock is on the file, so of several servers sharing the log, one rotates it and the others wait.
            fcntl.flock(self._file.fileno(), fcntl.LOCK_EX)
            try:
                # Another server may have rotated it while this one waited, and this one then just opens it again.
                if self._holds_path():
                    for number in range(self._keep - 1, 0, -1):
                        with contextlib.suppress(FileNotFoundError):
                            os.replace(self.rotated(number), self.rotated(number + 1))
                    os.replace(self.path, self.rotated(1))
            finally:
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            self._reopen()
        except OSError as error:
            raise AuditLogError(f"loupe couldn't rotate the audit log {self.path}: {error.strerror or error}") from None

    def write(self, record: Mapping[str, object]) -> None:
        """Append record as one line, after the time and the format version. Raises AuditLogError when it can't."""
        stamped = {
            "time": self._clock().astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "format_version": FORMAT_VERSION,
            **record,
        }
        # ASCII only, so a lone surrogate in a URL can't stop a line being written, and no line holds a raw newline.
        line = json.dumps(stamped, ensure_ascii=True, separators=(",", ":")) + "\n"
        with self._lock:
            # The line is ASCII, so its length is its size in bytes.
            self._make_room(len(line))
            try:
                self._file.write(line)
                self._file.flush()
                os.fsync(self._file.fileno())
            except OSError as error:
                raise AuditLogError(
                    f"loupe couldn't write to the audit log {self.path}: {error.strerror or error}"
                ) from None

    def close(self) -> None:
        with self._lock:
            self._file.close()


# Reading it back


@dataclass
class Summary:
    """What a set of audit logs adds up to."""

    calls: int = 0
    skipped: int = 0
    first: str | None = None
    last: str | None = None
    tools: Counter[str] = field(default_factory=Counter)
    backends: Counter[str] = field(default_factory=Counter)
    verdicts: Counter[str] = field(default_factory=Counter)
    outcomes: Counter[str] = field(default_factory=Counter)
    # Pieces of hidden text by how they were hidden, over every call.
    techniques: Counter[str] = field(default_factory=Counter)
    stripped: int = 0
    # How often each page hiding instructions was fetched.
    instruction_pages: Counter[str] = field(default_factory=Counter)

    def to_dict(self) -> dict[str, object]:
        return {
            "calls": self.calls,
            "skipped_lines": self.skipped,
            "first": self.first,
            "last": self.last,
            "tools": dict(self.tools.most_common()),
            "backends": dict(self.backends.most_common()),
            "verdicts": dict(self.verdicts.most_common()),
            "outcomes": dict(self.outcomes.most_common()),
            "hidden_by_technique": dict(self.techniques.most_common()),
            "pieces_taken_out": self.stripped,
            "pages_hiding_instructions": dict(self.instruction_pages.most_common()),
        }


def _lines(path: Path) -> Iterator[str | None]:
    """Each line of path, or None for one too long to be loupe's, read without holding more than one in memory."""
    with path.open(encoding="utf-8", errors="replace") as file:
        while True:
            line = file.readline(MAX_LINE_CHARACTERS + 1)
            if not line:
                return
            if len(line) > MAX_LINE_CHARACTERS and not line.endswith("\n"):
                while True:
                    rest = file.readline(MAX_LINE_CHARACTERS)
                    if not rest or rest.endswith("\n"):
                        break
                yield None
                continue
            yield line


def _record(line: str) -> Mapping[str, object] | None:
    """line as an audit record, or None when it isn't one this version of loupe wrote."""
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get("format_version") != FORMAT_VERSION:
        return None
    if not all(isinstance(record.get(name), str) for name in ("time", "tool", "url", "backend", "verdict", "outcome")):
        return None
    if record["verdict"] not in VERDICTS:
        return None
    return record


def _whole(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def summarize(paths: Sequence[Path]) -> Summary:
    """Every record in paths, added up. Raises OSError for a file that can't be read."""
    summary = Summary()
    for path in paths:
        for line in _lines(path):
            if line is not None and not line.strip():
                continue
            record = None if line is None else _record(line)
            if record is None:
                summary.skipped += 1
                continue
            summary.calls += 1
            time = str(record["time"])
            summary.first = time if summary.first is None else min(summary.first, time)
            summary.last = time if summary.last is None else max(summary.last, time)
            summary.tools[str(record["tool"])] += 1
            summary.backends[str(record["backend"])] += 1
            summary.verdicts[str(record["verdict"])] += 1
            summary.outcomes[str(record["outcome"])] += 1
            counts = record.get("counts_by_kind")
            if isinstance(counts, dict):
                for kind, count in counts.items():
                    summary.techniques[str(kind)] += _whole(count)
            stripped = record.get("stripped")
            if isinstance(stripped, list):
                summary.stripped += len(stripped)
            if record["verdict"] == "hides-instructions":
                summary.instruction_pages[str(record["url"]) or NO_URL] += 1
    return summary


def _listed(counts: Counter[str]) -> str:
    return ", ".join(f"{name} {count:,}" for name, count in counts.most_common())


def summary_text(summary: Summary) -> str:
    if not summary.calls:
        lines = ["No tool calls in the audit log."]
    else:
        lines = [
            f"{summary.calls:,} tool call{'' if summary.calls == 1 else 's'}, from {summary.first} to {summary.last}",
            f"Tools: {_listed(summary.tools)}",
            f"Backends: {_listed(summary.backends)}",
            "Pages:",
            *(
                f"  {count:,} {VERDICTS[verdict]}"
                for verdict, count in sorted(summary.verdicts.items(), key=lambda item: list(VERDICTS).index(item[0]))
            ),
            f"What loupe did: {_listed(summary.outcomes)}",
            f"Pieces of hidden text taken out: {summary.stripped:,}",
        ]
        if summary.techniques:
            lines.append(f"Hidden text found, by technique: {_listed(summary.techniques)}")
        if summary.instruction_pages:
            pages = summary.instruction_pages.most_common()
            lines.append(f"Pages hiding instructions ({len(pages):,}), most often fetched first:")
            lines += [f"  {url} ({count:,} time{'' if count == 1 else 's'})" for url, count in pages[:LISTED_PAGES]]
            if len(pages) > LISTED_PAGES:
                lines.append(f"  and {len(pages) - LISTED_PAGES:,} more; --json lists them all")
    if summary.skipped:
        lines.append(
            f"Skipped {summary.skipped:,} line{'' if summary.skipped == 1 else 's'} that "
            f"{'isn' if summary.skipped == 1 else 'aren'}'t audit records this version of loupe writes."
        )
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="loupe log", description="Read the audit log loupe mcp --audit-log writes.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="{summary}")
    summary = commands.add_parser(
        "summary",
        help="add up one or more audit logs",
        description=(
            "Add up one or more of loupe mcp's audit logs: the calls, what loupe found on the pages and what it did, "
            "and which pages hid instructions."
        ),
    )
    summary.add_argument("logs", nargs="+", type=Path, metavar="LOG", help="an audit log written by loupe mcp")
    summary.add_argument("--json", action="store_true", help="print the summary as JSON")
    return parser


def log_main(argv: Sequence[str]) -> int:
    arguments = _build_parser().parse_args(argv)
    try:
        summary = summarize(arguments.logs)
    except OSError as error:
        print(f"loupe: can't read the audit log {error.filename}: {error.strerror or error}", file=sys.stderr)
        return EXIT_USAGE
    if arguments.json:
        print(json.dumps(summary.to_dict(), indent=2, ensure_ascii=True))
    else:
        print(summary_text(summary), end="")
    return EXIT_OK
