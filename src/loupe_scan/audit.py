"""loupe mcp's audit log, one JSON line per tool call, and loupe log, which adds it up and exports it.

Each line says when a page was fetched, which tool fetched it, from where,
what loupe found and what it did about it: the counts by technique, and
where each piece it took out was. It never holds hidden text, the page's
markdown, or anything else the page wrote, apart from its URL, with any
user name and password, and the value of any parameter named like a secret,
replaced by REDACTED. The same goes for a URL in an error, and for every
line loupe log reads back, so a log written before loupe did this gives
none away either.

The log is opened for appending, created readable by its owner only, and
each line is flushed to disk before the tool answers. If a line can't be
written, the call fails rather than hand back a page the log doesn't show.
Given a size, the log is rotated before a line would take it past that size:
PATH becomes PATH.1, PATH.1 becomes PATH.2, and so on, and the oldest goes.

Each line is chained to the one before it: seq numbers the records, one up
from the line before, and prev is the SHA-256 of the line before, across
rotation too, so the first line of a new PATH follows the last of PATH.1.
loupe log verify walks the chain and names any line that was changed,
deleted or moved after loupe wrote it.

The chain alone can't show records cut from the end. Given a heads file,
the log adds a line to it, the last record's seq and hash, each time it
rotates and when it's closed after writing, and never rewrites one, so
loupe log verify --heads can show that every record a head names, and not
rotated out since, is still there as loupe wrote it. The newest head's
record can't have been rotated out, as each rotation adds a newer head.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import hashlib
import json
import os
import re
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Final
from urllib.parse import urlsplit

from loupe_scan.output_files import open_without_following
from loupe_scan.urls import MAX_URL_CHARACTERS, redact_url, redact_urls

FORMAT_VERSION: Final[int] = 1
# What the first line of a chain names as the line before it, which it doesn't have.
CHAIN_START: Final[str] = "0" * 64
# How much of the end of a log is read at a time to find its last line.
_TAIL_CHUNK: Final[int] = 65536
# A line longer than this isn't one loupe wrote, and isn't read into memory whole.
MAX_LINE_CHARACTERS: Final[int] = 1_000_000
# A line of a heads file: a record's seq and the SHA-256 of its line.
_HEAD: Final[re.Pattern[str]] = re.compile(r"([1-9][0-9]{0,17}) ([0-9a-f]{64})")
# Longer than any line _HEAD matches, so a line past it isn't a head and isn't read into memory whole.
_MAX_HEAD_CHARACTERS: Final[int] = 128
# How many pages hiding instructions, and how many hosts, the text summary lists.
LISTED_PAGES: Final[int] = 20
# How many rotated logs a log with a size limit keeps, unless told otherwise.
DEFAULT_KEEP: Final[int] = 5
EXIT_OK: Final[int] = 0
# loupe log verify found a line out of place in the chain.
EXIT_BROKEN: Final[int] = 1
EXIT_USAGE: Final[int] = 2
# How the summary names a proxied call's page when the call named none.
NO_URL: Final[str] = "(no URL in the call)"

VERDICTS: Final[dict[str, str]] = {
    "hides-instructions": "hid text worded like instructions to an AI",
    "hides-text": "hid text, none of it worded like instructions",
    "no-hidden-text": "hid nothing loupe found",
    "not-scanned": "couldn't be scanned",
    "no-text": "gave loupe no text to read",
}
# Each verdict in a host's line of the text summary.
_HOST_VERDICTS: Final[dict[str, str]] = {
    "hides-instructions": "hid instructions",
    "hides-text": "hid other text",
    "no-hidden-text": "hid nothing",
    "not-scanned": "not scanned",
    "no-text": "no text",
}
# loupe log export's columns, in order.
EXPORT_FIELDS: Final[tuple[str, ...]] = (
    "time",
    "tool",
    "url",
    "host",
    "backend",
    "mode",
    "strip",
    "scan",
    "verdict",
    "outcome",
    "hidden",
    "instruction_like",
    "taken_out",
    "cached",
    "error",
    "overlaid_instruction_like",
    "generated_unjudged",
    "matching_timed_out",
    "flashes_unjudged",
    "fell_back",
)
# A spreadsheet reads a cell starting with one of these as a formula, so an exported cell that does gets a ' first.
_FORMULA_STARTS: Final[tuple[str, ...]] = ("=", "+", "-", "@", "\t", "\r")
_SPAN: Final[re.Pattern[str]] = re.compile(r"(\d{1,6})([mhdw])")
_SPAN_SECONDS: Final[dict[str, int]] = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


class AuditLogError(Exception):
    """The audit log couldn't be opened or written. The message names the file and says why."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def logged_url(url: str) -> str:
    """url as the log keeps it: with its secrets replaced, as redact_url does, then cut to MAX_URL_CHARACTERS."""
    return redact_url(url)[:MAX_URL_CHARACTERS]


def _redacted(name: str, value: object) -> object:
    """A record's value as the log writes it, and as loupe log reads it back: a URL's secrets replaced."""
    if not isinstance(value, str):
        return value
    # The url field is one URL, even one with a space in it that ends a URL found in text.
    return logged_url(value) if name == "url" else redact_urls(value)


@dataclass(frozen=True)
class _LastLine:
    """What the next line of a log needs to know about the line before it."""

    digest: str
    # 0 when it isn't a chained record.
    seq: int
    # Whether it ends with a line break, as every line loupe finishes writing does.
    ended: bool


def _seq_of(line: bytes) -> int:
    """A line's seq, or 0 when it isn't a chained record."""
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return 0
    seq = record.get("seq") if isinstance(record, dict) else None
    return seq if isinstance(seq, int) and not isinstance(seq, bool) and seq > 0 else 0


def _last_line_of(descriptor: int) -> _LastLine | None:
    """The last line of the open file, read from its end, or None when the file is empty."""
    size = os.fstat(descriptor).st_size
    if size == 0:
        return None
    ended = os.pread(descriptor, 1, size - 1) == b"\n"
    end = size - 1 if ended else size
    start = end
    while start > 0:
        chunk_start = max(0, start - _TAIL_CHUNK)
        newline = os.pread(descriptor, start - chunk_start, chunk_start).rfind(b"\n")
        if newline >= 0:
            start = chunk_start + newline + 1
            break
        start = chunk_start
    digest = hashlib.sha256()
    for offset in range(start, end, _TAIL_CHUNK):
        digest.update(os.pread(descriptor, min(_TAIL_CHUNK, end - offset), offset))
    seq = _seq_of(os.pread(descriptor, end - start, start)) if end - start <= MAX_LINE_CHARACTERS else 0
    return _LastLine(digest.hexdigest(), seq, ended)


class AuditLog:
    """An open audit log. Lines from tool calls on several threads are written whole, one after another.

    With max_bytes, a line that would take the log past it rotates the log first, keeping keep rotated logs. A log
    holding nothing yet takes a line of any size, so one long line can't make it rotate forever. Several servers can
    share a log: each line is written holding a lock on the file at PATH, so the chain runs through every server's
    lines in order, and a server that finds PATH is no longer the file it holds, because another rotated it or
    someone moved or deleted it, opens PATH again.

    With heads, each rotation, and closing the log after this server wrote to it, adds the last record's seq and
    hash to that file, under the same lock, so the heads of servers sharing the log go in the order of their lines.
    Nothing goes there when the log opens: the head from before is what shows records cut while no server ran.
    """

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] = _now,
        max_bytes: int | None = None,
        keep: int = DEFAULT_KEEP,
        heads: Path | None = None,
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
        self._heads: IO[str] | None = None
        self._heads_path = heads
        # Whether this server wrote a line, so closing a log it never wrote to adds no head.
        self._wrote = False
        if heads is not None:
            try:
                self._heads = self._open_heads(heads)
            except AuditLogError:
                self._file.close()
                raise

    def __repr__(self) -> str:
        return f"AuditLog({str(self.path)!r})"

    def rotated(self, number: int) -> Path:
        """Where the log's numberth rotated file is: PATH.1 the newest."""
        return self.path.with_name(f"{self.path.name}.{number}")

    def _open(self) -> IO[str]:
        # Readable as well, so the chain can read the last line through the file it appends to.
        descriptor = open_without_following(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(descriptor, "a", encoding="utf-8")

    def _open_heads(self, heads: Path) -> IO[str]:
        """The heads file opened for appending, created readable by its owner only, so a path loupe can't write to
        stops the server now rather than at the first rotation. Raises AuditLogError for that, and for one of the
        log's own files, which a head would break."""
        given, log = heads.resolve(), self.path.resolve()
        if given.parent == log.parent and re.fullmatch(rf"{re.escape(log.name)}(?:\.[0-9]+)?", given.name):
            raise AuditLogError(f"the audit log's heads can't go in {heads}, one of the log's own files")
        try:
            descriptor = open_without_following(heads, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        except OSError as error:
            raise AuditLogError(
                f"loupe can't open the audit log's heads file {heads}: {error.strerror or error}"
            ) from None
        return os.fdopen(descriptor, "a", encoding="ascii")

    def _add_head(self, last: _LastLine | None) -> None:
        """Add last, the log's last line, to the heads file, when there is one and last is a record. Called holding
        the lock on the file at the log's path. Raises AuditLogError when it can't."""
        if self._heads is None or last is None or last.seq == 0:
            return
        descriptor = self._heads.fileno()
        try:
            size = os.fstat(descriptor).st_size
            # A head cut short, say by a crash, gets a line break first, so this one starts a line of its own.
            broken = size > 0 and os.pread(descriptor, 1, size - 1) != b"\n"
            self._heads.write(("\n" if broken else "") + f"{last.seq} {last.digest}\n")
            self._heads.flush()
            os.fsync(descriptor)
        except OSError as error:
            raise AuditLogError(
                f"loupe couldn't write to the audit log's heads file {self._heads_path}: {error.strerror or error}"
            ) from None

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

    def _lock_path(self) -> None:
        """Hold the lock on the file at the log's path, opening it again first if it's no longer the file this log
        holds. Called under self._lock. Raises AuditLogError when it can't."""
        try:
            while True:
                if not self._holds_path():
                    self._reopen()
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX)
                # Another server may have rotated the log while this one waited for the lock.
                if self._holds_path():
                    return
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError as error:
            raise AuditLogError(
                f"loupe can't open the audit log {self.path} again: {error.strerror or error}"
            ) from None

    def _rotation_due(self, size: int) -> bool:
        if self._max_bytes is None:
            return False
        held = os.fstat(self._file.fileno()).st_size
        return held > 0 and held + size > self._max_bytes

    def _rotate(self) -> None:
        """Add the head of the log as it stands, then rotate it and hold the lock on the new file at its path. Called
        holding the lock on the old one. Raises AuditLogError when it can't, before rotating if it's the head."""
        self._add_head(_last_line_of(self._file.fileno()))
        try:
            for number in range(self._keep - 1, 0, -1):
                with contextlib.suppress(FileNotFoundError):
                    os.replace(self.rotated(number), self.rotated(number + 1))
            os.replace(self.path, self.rotated(1))
        except OSError as error:
            raise AuditLogError(f"loupe couldn't rotate the audit log {self.path}: {error.strerror or error}") from None
        # Opening the new file closes the old one, which lets go of its lock, and a server waiting on that lock
        # then finds the path holds another file.
        self._lock_path()

    def _last_line(self) -> _LastLine | None:
        """The log's last line, or PATH.1's when PATH is empty, or None when neither has one. Called holding the
        lock."""
        found = _last_line_of(self._file.fileno())
        if found is not None:
            return found
        try:
            descriptor = open_without_following(self.rotated(1), os.O_RDONLY)
        except FileNotFoundError:
            return None
        try:
            found = _last_line_of(descriptor)
        finally:
            os.close(descriptor)
        # Its line break, if it has none, isn't the new file's to write.
        return None if found is None else _LastLine(found.digest, found.seq, ended=True)

    def _chained_line(self, record: Mapping[str, object]) -> str:
        last = self._last_line()
        stamped = {
            "time": self._clock().astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "format_version": FORMAT_VERSION,
            "seq": 1 if last is None else last.seq + 1,
            "prev": CHAIN_START if last is None else last.digest,
            **record,
        }
        # ASCII only, so a lone surrogate in a URL can't stop a line being written, and no line holds a raw newline.
        line = json.dumps(stamped, ensure_ascii=True, separators=(",", ":")) + "\n"
        # A line cut short, say by a crash, gets a line break first, so this record starts a line of its own.
        return line if last is None or last.ended else "\n" + line

    def write(self, record: Mapping[str, object]) -> None:
        """Append record as one line, after the time, the format version and its place in the chain. Raises
        AuditLogError when it can't."""
        redacted = {name: _redacted(name, value) for name, value in record.items()}
        with self._lock:
            self._lock_path()
            try:
                line = self._chained_line(redacted)
                # The line is ASCII, so its length is its size in bytes.
                if self._rotation_due(len(line)):
                    self._rotate()
                    line = self._chained_line(redacted)
                self._file.write(line)
                self._file.flush()
                os.fsync(self._file.fileno())
                self._wrote = True
            except OSError as error:
                raise AuditLogError(
                    f"loupe couldn't write to the audit log {self.path}: {error.strerror or error}"
                ) from None
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)

    def close(self) -> None:
        """Close the log, after adding its head to the heads file when this server wrote to it. Raises AuditLogError
        when the head can't be added; both files are closed all the same."""
        with self._lock:
            try:
                if self._heads is not None and self._wrote:
                    self._lock_path()
                    try:
                        self._add_head(self._last_line())
                    finally:
                        with contextlib.suppress(OSError):
                            fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            finally:
                # So closing again adds no second head and doesn't touch the closed file.
                self._wrote = False
                self._file.close()
                if self._heads is not None:
                    self._heads.close()


# Reading it back


def parsed_time(text: str) -> datetime | None:
    """text as a time with an offset, taken as UTC when it has none, or None when it isn't one in ISO 8601 or falls
    outside the calendar in UTC."""
    # Python 3.10 reads neither a Z for UTC nor every form of ISO 8601, only the forms datetime.isoformat writes.
    if text[-1:] in ("Z", "z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    parsed = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    try:
        parsed.astimezone(timezone.utc)
    except OverflowError:
        # An offset that takes it past either end of the calendar, as on 1 January of the year 1 at +23:59, which no
        # call loupe logged has, and which can't be put beside other times.
        return None
    return parsed


def since_time(value: str, now: datetime) -> datetime:
    """When --since VALUE starts: a span back from now, such as 30m, 12h, 7d or 2w, or a date or a time in ISO 8601,
    taken as UTC when it has no offset. Raises ValueError for anything else."""
    span = _SPAN.fullmatch(value.strip())
    if span is not None:
        try:
            return now - timedelta(seconds=int(span[1]) * _SPAN_SECONDS[span[2]])
        except OverflowError:
            raise ValueError(f"{value} goes back further than any date") from None
    parsed = parsed_time(value.strip())
    if parsed is None:
        raise ValueError(
            f"{value!r} is neither a span back from now, such as 12h or 7d, nor a date or time such as 2026-12-01 "
            "or 2026-12-01T09:30Z"
        )
    return parsed


def _shown_time(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def host_of(url: str) -> str | None:
    """The host a logged URL names, in lower case, or None when it names none."""
    try:
        return urlsplit(url).hostname or None
    except ValueError:
        return None


@dataclass
class Tally:
    """The lines read_records passed over."""

    # Lines that aren't records this version of loupe writes.
    skipped: int = 0
    # Records from before --since.
    left_out: int = 0


def read_records(
    paths: Sequence[Path], tally: Tally, *, since: datetime | None = None
) -> Iterator[Mapping[str, object]]:
    """Each record in paths, in order, from since on when given, counting in tally what it passes over. Raises
    OSError for a file that can't be read."""
    for path in paths:
        for line in _lines(path):
            if line is not None and not line.strip():
                continue
            record = None if line is None else _record(line)
            when = None if record is None else parsed_time(str(record["time"]))
            if record is None or when is None:
                tally.skipped += 1
                continue
            if since is not None and when < since:
                tally.left_out += 1
                continue
            yield record


@dataclass
class Summary:
    """What a set of audit logs adds up to."""

    calls: int = 0
    skipped: int = 0
    # With --since: when it starts, and how many calls before it were left out.
    since: datetime | None = None
    left_out: int = 0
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
    # How often each page was fetched that left text worded like instructions under an overlay, where the model got it.
    overlay_pages: Counter[str] = field(default_factory=Counter)
    # Calls to pages with ::before and ::after rules loupe left unjudged.
    unjudged_calls: int = 0
    # Calls to pages with text that comes and goes loupe left unjudged.
    flash_calls: int = 0
    # Each host's calls by verdict.
    hosts: dict[str, Counter[str]] = field(default_factory=dict)

    def hosts_by_calls(self) -> list[tuple[str, Counter[str]]]:
        """Each host with its verdicts, the host with most calls first, then by name."""
        return sorted(self.hosts.items(), key=lambda item: (-item[1].total(), item[0]))

    def to_dict(self) -> dict[str, object]:
        return {
            "calls": self.calls,
            "skipped_lines": self.skipped,
            "since": None if self.since is None else _shown_time(self.since),
            "left_out_before_since": self.left_out,
            "first": self.first,
            "last": self.last,
            "tools": dict(self.tools.most_common()),
            "backends": dict(self.backends.most_common()),
            "verdicts": dict(self.verdicts.most_common()),
            "outcomes": dict(self.outcomes.most_common()),
            "hidden_by_technique": dict(self.techniques.most_common()),
            "pieces_taken_out": self.stripped,
            "pages_hiding_instructions": dict(self.instruction_pages.most_common()),
            "pages_with_instructions_under_an_overlay": dict(self.overlay_pages.most_common()),
            "calls_with_rules_unjudged": self.unjudged_calls,
            "calls_with_flashes_unjudged": self.flash_calls,
            "hosts": {
                host: {"calls": verdicts.total(), "verdicts": dict(verdicts.most_common())}
                for host, verdicts in self.hosts_by_calls()
            },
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
    except (ValueError, RecursionError):
        # RecursionError: arrays or objects nested deeper than Python's stack, which loupe never writes.
        return None
    if not isinstance(record, dict) or record.get("format_version") != FORMAT_VERSION:
        return None
    if not all(isinstance(record.get(name), str) for name in ("time", "tool", "url", "backend", "verdict", "outcome")):
        return None
    if record["verdict"] not in VERDICTS:
        return None
    return {name: _redacted(name, value) for name, value in record.items()}


# Checking the chain


@dataclass(frozen=True)
class _Place:
    """Where a record says it sits in the chain. seq is None for a record written before loupe chained its log."""

    seq: int | None
    prev: str | None


_DIGEST: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")


def _place(raw: bytes) -> _Place | None:
    """Where the line raw sits in the chain, or None when it isn't a record loupe writes. A line with no seq or prev
    is a record from before loupe chained its log when it's one loupe log reads."""
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    if "seq" not in record and "prev" not in record:
        return _Place(None, None) if _record(raw.decode("utf-8", errors="replace")) is not None else None
    seq, prev = record.get("seq"), record.get("prev")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return None
    if not isinstance(prev, str) or not _DIGEST.fullmatch(prev):
        return None
    return _Place(seq, prev)


def _chain_lines(path: Path) -> Iterator[tuple[str, bytes | None]]:
    """Each line of path as the SHA-256 of its bytes, without its line break, and those bytes, or None in their place
    for a line too long to be loupe's, read without holding more than one in memory."""
    with path.open("rb") as file:
        while True:
            line = file.readline(MAX_LINE_CHARACTERS + 1)
            if not line:
                return
            digest = hashlib.sha256()
            if len(line) > MAX_LINE_CHARACTERS and not line.endswith(b"\n"):
                digest.update(line)
                while True:
                    rest = file.readline(MAX_LINE_CHARACTERS)
                    digest.update(rest.removesuffix(b"\n"))
                    if not rest or rest.endswith(b"\n"):
                        break
                yield digest.hexdigest(), None
                continue
            raw = line.removesuffix(b"\n")
            digest.update(raw)
            yield digest.hexdigest(), raw


def log_files(path: Path) -> list[Path]:
    """The files of the log at path, oldest first: its rotated files, PATH.N down to PATH.1, then PATH."""
    rotated: list[Path] = []
    while (candidate := path.with_name(f"{path.name}.{len(rotated) + 1}")).exists():
        rotated.append(candidate)
    return [*reversed(rotated), path]


@dataclass(frozen=True)
class _Before:
    """The line before the one being checked."""

    where: str
    digest: str
    seq: int | None


def _out_of_place(place: _Place, before: _Before | None) -> str | None:
    """Why a chained record doesn't follow the line before it, or None when it does."""
    if before is None:
        # The oldest line kept: whatever came before it was rotated out, or nothing did.
        return None
    if place.seq == 1 and place.prev == CHAIN_START:
        return f"starts a chain of its own, so it doesn't follow {before.where}"
    if before.seq is not None and place.seq is not None:
        if place.seq <= before.seq:
            return f"is record {place.seq:,}, out of order after record {before.seq:,} at {before.where}"
        if place.seq > before.seq + 1:
            first, last = before.seq + 1, place.seq - 1
            missing = f"record {first:,} is" if first == last else f"records {first:,} to {last:,} are"
            return f"is record {place.seq:,} and follows record {before.seq:,} at {before.where}, so {missing} missing"
    if place.prev != before.digest:
        if before.seq is not None:
            return (
                f"holds another hash for the line before it, so {before.where} was changed after loupe wrote it, "
                "or this line's prev was"
            )
        return f"doesn't follow the line before it, at {before.where}"
    return None


@dataclass
class ChainCheck:
    """What loupe log verify found, walking the chain of a log's files."""

    files: list[Path]
    lines: int = 0
    records: int = 0
    # Records at the start of the log written before loupe chained it, which nothing can check.
    unchained: int = 0
    first: int | None = None
    last_digest: str | None = None
    head_found: bool = False
    # The heads file given, how many of its heads name records the log still keeps, and how many were rotated out.
    heads: Path | None = None
    heads_checked: int = 0
    heads_rotated_out: int = 0
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _KeptHead:
    """A line of a heads file: where it is, and the record it names."""

    where: str
    seq: int
    digest: str


def _read_heads(path: Path, problems: list[str]) -> list[_KeptHead]:
    """Each head in the heads file at path, in order, naming in problems each line that isn't one. Raises OSError for
    a file that can't be read."""
    heads: list[_KeptHead] = []
    with path.open("rb") as file:
        number = 0
        while line := file.readline(_MAX_HEAD_CHARACTERS + 1):
            number += 1
            # The rest of a line too long to be a head, read and dropped.
            while not line.endswith(b"\n") and (rest := file.readline(_MAX_HEAD_CHARACTERS)):
                line = line[:_MAX_HEAD_CHARACTERS] + rest
            match = _HEAD.fullmatch(line.removesuffix(b"\n").decode("ascii", errors="replace"))
            if match is None:
                problems.append(f"{path}:{number}: isn't a head loupe writes")
            else:
                heads.append(_KeptHead(f"{path}:{number}", int(match.group(1)), match.group(2)))
    return heads


def _head_problem(head: _KeptHead, found: Mapping[int, set[str]], first: int | None, last: int | None) -> str | None:
    """Why the log doesn't hold the record head names as loupe wrote it, or None when it does. found holds the hashes
    of the log's records with the seqs heads name, and first and last are the seqs of its first and last records."""
    if head.digest in found.get(head.seq, set()):
        return None
    if first is None or last is None:
        return f"{head.where}: names record {head.seq:,}, but the log holds no records, so it was emptied or replaced"
    if head.seq < first:
        return (
            f"{head.where}: names record {head.seq:,}, the newest head, but the oldest record kept is record "
            f"{first:,}, so the log was replaced, or rotated past it without adding a head"
        )
    if head.seq > last:
        return (
            f"{head.where}: names record {head.seq:,}, but the log ends at record {last:,}, so records from the end "
            "were deleted"
        )
    if head.seq in found:
        return (
            f"{head.where}: names record {head.seq:,} with another hash, so that record was changed after loupe "
            "wrote it, or the log was replaced"
        )
    return f"{head.where}: names record {head.seq:,}, which the log doesn't hold"


def verify_chain(path: Path, *, head: str | None = None, heads: Path | None = None) -> ChainCheck:
    """Walk the chain through the log at path and its rotated files, and name each line out of place. With head, the
    hash of a line an earlier check reported last, the log must still hold that line. With heads, the heads file the
    log added to, it must still hold each record a head names, unless that record was rotated out, which the newest
    head's can't be: a log replaced by one starting past every head would pass them all over otherwise. Raises
    OSError for a file that can't be read."""
    check = ChainCheck(log_files(path), heads=heads)
    kept = [] if heads is None else _read_heads(heads, check.problems)
    wanted = {kept_head.seq for kept_head in kept}
    found: dict[int, set[str]] = {}
    last: int | None = None
    before: _Before | None = None
    for file in check.files:
        for number, (digest, raw) in enumerate(_chain_lines(file), 1):
            where = f"{file}:{number}"
            check.lines += 1
            check.head_found = check.head_found or digest == head
            place = None if raw is None else _place(raw)
            if place is None:
                check.problems.append(f"{where}: isn't a record loupe writes")
            elif place.seq is None:
                if check.first is None:
                    check.unchained += 1
                else:
                    check.problems.append(f"{where}: has no place in the chain, so it was added after loupe wrote it")
            else:
                check.records += 1
                check.first = place.seq if check.first is None else check.first
                last = place.seq
                if place.seq in wanted:
                    found.setdefault(place.seq, set()).add(digest)
                problem = _out_of_place(place, before)
                if problem is not None:
                    check.problems.append(f"{where}: {problem}")
            before = _Before(where, digest, None if place is None else place.seq)
    check.last_digest = None if before is None else before.digest
    if head is not None and not check.head_found:
        check.problems.append(
            f"{path}: no line has the hash {head}, so lines from the end were deleted, or the log was replaced"
        )
    newest = max(wanted, default=None)
    for kept_head in kept:
        if check.first is not None and kept_head.seq < check.first and kept_head.seq != newest:
            check.heads_rotated_out += 1
            continue
        check.heads_checked += 1
        problem = _head_problem(kept_head, found, check.first, last)
        if problem is not None:
            check.problems.append(problem)
    return check


def chain_text(check: ChainCheck) -> str:
    """loupe log verify's report."""
    if check.lines == 0:
        return f"{check.files[-1]} has no lines to check.\n"
    count = f"{check.lines:,} line{'' if check.lines == 1 else 's'}"
    lines = [f"Checked {count} in {', '.join(str(file) for file in check.files)}."]
    if check.unchained:
        lines.append(
            f"The first {check.unchained:,} were written before loupe chained its log, so nothing shows whether "
            "they were changed."
        )
    if check.first is not None and check.first > 1 and not check.unchained:
        lines.append(f"The oldest record kept is record {check.first:,}: those before it were rotated out.")
    if check.heads is not None:
        checked = f"{check.heads_checked:,} head{'' if check.heads_checked == 1 else 's'}"
        rotated = (
            f", and passed over {check.heads_rotated_out:,} naming records rotated out"
            if check.heads_rotated_out
            else ""
        )
        lines.append(f"Checked {checked} from {check.heads}{rotated}.")
    lines.extend(check.problems)
    if check.problems:
        lines.append(f"Found {len(check.problems):,} line{'' if len(check.problems) == 1 else 's'} out of place.")
    else:
        lines.append("The chain holds: no line was changed, deleted or moved after loupe wrote it.")
    lines.append(
        f"The last line's hash is {check.last_digest}. The chain can't show lines deleted from the end, so keep the "
        "hash where this machine can't change it, and pass it to --head next time, or have loupe mcp "
        "--audit-log-heads keep each head and pass that file to --heads."
    )
    return "\n".join(lines) + "\n"


def _whole(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def summarize(paths: Sequence[Path], *, since: datetime | None = None) -> Summary:
    """Every record in paths, from since on when given, added up. Raises OSError for a file that can't be read."""
    summary = Summary(since=since)
    tally = Tally()
    for record in read_records(paths, tally, since=since):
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
        if _whole(record.get("overlaid_instruction_like")):
            summary.overlay_pages[str(record["url"]) or NO_URL] += 1
        if _whole(record.get("generated_unjudged")):
            summary.unjudged_calls += 1
        if _whole(record.get("flashes_unjudged")):
            summary.flash_calls += 1
        summary.hosts.setdefault(host_of(str(record["url"])) or NO_URL, Counter())[str(record["verdict"])] += 1
    summary.skipped, summary.left_out = tally.skipped, tally.left_out
    return summary


# The audit log's summary as loupe mcp --audit-resource serves it, and how many pages hiding instructions and how many
# hosts it lists, the most often fetched first. loupe log summary --json lists them all.
AUDIT_SUMMARY_URI: Final[str] = "loupe://audit/summary"
RESOURCE_LISTED: Final[int] = 50


def summary_resource(path: Path) -> str:
    """The log at path, its rotated files included, added up as loupe log summary --json adds it up, as JSON in ASCII,
    with its pages hiding instructions and its hosts cut to the RESOURCE_LISTED most often fetched and a count of the
    rest. A log not written yet adds up to nothing. Raises OSError for a file that can't be read."""
    summary = summarize([file for file in log_files(path) if file.exists()])
    pages = summary.instruction_pages.most_common()
    hosts = summary.hosts_by_calls()
    data = summary.to_dict()
    data["pages_hiding_instructions"] = dict(pages[:RESOURCE_LISTED])
    data["more_pages_hiding_instructions"] = max(0, len(pages) - RESOURCE_LISTED)
    overlaid = summary.overlay_pages.most_common()
    data["pages_with_instructions_under_an_overlay"] = dict(overlaid[:RESOURCE_LISTED])
    data["more_pages_with_instructions_under_an_overlay"] = max(0, len(overlaid) - RESOURCE_LISTED)
    data["hosts"] = {
        host: {"calls": verdicts.total(), "verdicts": dict(verdicts.most_common())}
        for host, verdicts in hosts[:RESOURCE_LISTED]
    }
    data["more_hosts"] = max(0, len(hosts) - RESOURCE_LISTED)
    return json.dumps(data, indent=2)


def _listed(counts: Counter[str]) -> str:
    return ", ".join(f"{name} {count:,}" for name, count in counts.most_common())


def _host_line(host: str, verdicts: Counter[str]) -> str:
    calls = verdicts.total()
    each = ", ".join(f"{verdicts[verdict]:,} {said}" for verdict, said in _HOST_VERDICTS.items() if verdicts[verdict])
    return f"  {host}: {calls:,} call{'' if calls == 1 else 's'} ({each})"


def summary_text(summary: Summary) -> str:
    since = "" if summary.since is None else f" since {_shown_time(summary.since)}"
    if not summary.calls:
        lines = [f"No tool calls in the audit log{since}."]
    else:
        calls = f"{summary.calls:,} tool call{'' if summary.calls == 1 else 's'}{since}"
        lines = [
            f"{calls}, from {summary.first} to {summary.last}",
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
        if summary.overlay_pages:
            pages = summary.overlay_pages.most_common()
            lines.append(
                f"Pages handing the agent text under an overlay worded like instructions ({len(pages):,}), most often "
                "fetched first:"
            )
            lines += [f"  {url} ({count:,} time{'' if count == 1 else 's'})" for url, count in pages[:LISTED_PAGES]]
            if len(pages) > LISTED_PAGES:
                lines.append(f"  and {len(pages) - LISTED_PAGES:,} more; --json lists them all")
        for what, count in (
            ("::before and ::after rules", summary.unjudged_calls),
            ("text that comes and goes", summary.flash_calls),
        ):
            if count:
                lines.append(
                    f"Calls to pages with {what} loupe left unjudged: {count:,} call{'' if count == 1 else 's'}"
                )
        hosts = summary.hosts_by_calls()
        lines.append(f"Hosts ({len(hosts):,}), most calls first:")
        lines += [_host_line(host, verdicts) for host, verdicts in hosts[:LISTED_PAGES]]
        if len(hosts) > LISTED_PAGES:
            lines.append(f"  and {len(hosts) - LISTED_PAGES:,} more; --json lists them all")
    if summary.left_out:
        lines.append(f"Left out {summary.left_out:,} call{'' if summary.left_out == 1 else 's'} from before then.")
    if summary.skipped:
        lines.append(_skipped_note(summary.skipped))
    return "\n".join(lines) + "\n"


def _cell(value: str | int | bool | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    # Python 3.10's csv can't write a NUL, and a spreadsheet would cut the cell at one, so it's written as U+FFFD.
    value = value.replace("\x00", "\ufffd")
    return f"'{value}" if value.startswith(_FORMULA_STARTS) else value


def _text(record: Mapping[str, object], name: str) -> str | None:
    value = record.get(name)
    return value if isinstance(value, str) else None


def export_row(record: Mapping[str, object]) -> dict[str, str | int | bool | None]:
    """A record as loupe log export writes it: EXPORT_FIELDS, each None where the record doesn't have it."""
    stripped = record.get("stripped")
    cached = record.get("cached")
    url = str(record["url"])
    return {
        "time": str(record["time"]),
        "tool": str(record["tool"]),
        "url": url,
        "host": host_of(url),
        "backend": str(record["backend"]),
        "mode": _text(record, "mode"),
        "strip": _text(record, "strip"),
        "scan": _text(record, "scan"),
        "verdict": str(record["verdict"]),
        "outcome": str(record["outcome"]),
        "hidden": _whole(record.get("hidden")),
        "instruction_like": _whole(record.get("instruction_like")),
        "taken_out": len(stripped) if isinstance(stripped, list) else 0,
        "cached": cached if isinstance(cached, bool) else None,
        "error": _text(record, "error"),
        "overlaid_instruction_like": _whole(record.get("overlaid_instruction_like")),
        "generated_unjudged": _whole(record.get("generated_unjudged")),
        "matching_timed_out": record.get("matching_timed_out") is True,
        "flashes_unjudged": _whole(record.get("flashes_unjudged")),
        "fell_back": _text(record, "fell_back"),
    }


def export(records: Iterator[Mapping[str, object]], output: IO[str], *, as_json: bool) -> int:
    """Write each record to output as it's read, as CSV or as a JSON array, and return how many there were."""
    written = 0
    if as_json:
        for record in records:
            output.write(("[\n" if not written else ",\n") + json.dumps(export_row(record), ensure_ascii=True))
            written += 1
        output.write("\n]\n" if written else "[]\n")
        return written
    # Every cell of a record is quoted, so a carriage return in one stays in it. Python 3.10's csv quotes only the
    # characters of the line ending it writes, and a spreadsheet reads a bare carriage return as the end of a row, so
    # a value could start a row of its own, with a formula in its first cell. The header is loupe's own words.
    output.write(",".join(EXPORT_FIELDS) + "\n")
    writer = csv.writer(output, lineterminator="\n", quoting=csv.QUOTE_ALL)
    for record in records:
        row = export_row(record)
        writer.writerow([_cell(row[name]) for name in EXPORT_FIELDS])
        written += 1
    return written


def _since_argument(now: Callable[[], datetime]) -> Callable[[str], datetime]:
    def since(value: str) -> datetime:
        try:
            return since_time(value, now())
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from None

    return since


_SINCE_HELP: Final[str] = (
    "only the calls from WHEN on: a span back from now, such as 30m, 12h, 7d or 2w, or a date or time in ISO 8601, "
    "such as 2026-12-01 or 2026-12-01T09:30Z, taken as UTC without an offset"
)


def _build_parser(now: Callable[[], datetime] = _now) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="loupe log", description="Read the audit log loupe mcp --audit-log writes.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="{summary,export,dashboard,verify}")
    summary = commands.add_parser(
        "summary",
        help="add up one or more audit logs",
        description=(
            "Add up one or more of loupe mcp's audit logs: the calls, what loupe found on the pages and what it did, "
            "which pages hid instructions, and each host's calls."
        ),
    )
    summary.add_argument("logs", nargs="+", type=Path, metavar="LOG", help="an audit log written by loupe mcp")
    summary.add_argument("--json", action="store_true", help="print the summary as JSON")
    summary.add_argument("--since", type=_since_argument(now), metavar="WHEN", help=_SINCE_HELP)
    exporting = commands.add_parser(
        "export",
        help="write the records of one or more audit logs as CSV or JSON",
        description=(
            "Write each record of one or more of loupe mcp's audit logs to standard output, one row each, with the "
            f"columns {', '.join(EXPORT_FIELDS)}. A CSV cell starting with =, +, -, @, a tab or a carriage return "
            "gets a ' first, so a spreadsheet doesn't run it as a formula."
        ),
    )
    exporting.add_argument("logs", nargs="+", type=Path, metavar="LOG", help="an audit log written by loupe mcp")
    exporting.add_argument(
        "--format", choices=("csv", "json"), default="csv", help="CSV with a header row, or a JSON array (default: csv)"
    )
    exporting.add_argument("--since", type=_since_argument(now), metavar="WHEN", help=_SINCE_HELP)
    dashboard = commands.add_parser(
        "dashboard",
        help="draw one or more audit logs as an HTML page",
        description=(
            "Write one or more of loupe mcp's audit logs as a self-contained HTML page: the calls over time by "
            "verdict, the hidden text found by technique, each host's calls and findings, and the pages strip mode "
            "took most out of. The page runs no scripts and loads nothing from the web."
        ),
    )
    dashboard.add_argument("logs", nargs="+", type=Path, metavar="LOG", help="an audit log written by loupe mcp")
    dashboard.add_argument(
        "-o", "--output", type=Path, required=True, metavar="FILE", help="where to write the page, in place of it"
    )
    dashboard.add_argument("--since", type=_since_argument(now), metavar="WHEN", help=_SINCE_HELP)
    verifying = commands.add_parser(
        "verify",
        help="check that no line of an audit log was changed, deleted or moved",
        description=(
            "Walk the chain through loupe mcp's audit log, from its oldest rotated file to the log itself, and name "
            "each line that was changed, deleted or moved after loupe wrote it. Exits 0 when the chain holds and 1 "
            "when a line is out of place."
        ),
    )
    verifying.add_argument(
        "log", type=Path, metavar="LOG", help="the path loupe mcp --audit-log was given; LOG.1 and on are read too"
    )
    verifying.add_argument(
        "--head", type=_digest_argument, metavar="HASH", help="the last line's hash an earlier verify printed"
    )
    verifying.add_argument(
        "--heads",
        type=Path,
        metavar="FILE",
        help=(
            "the file loupe mcp --audit-log-heads added the log's heads to: each record a head names must still be "
            "there as loupe wrote it, unless it was rotated out"
        ),
    )
    return parser


def _digest_argument(value: str) -> str:
    if not _DIGEST.fullmatch(value.strip().lower()):
        raise argparse.ArgumentTypeError(f"{value!r} isn't a SHA-256 hash of 64 hexadecimal digits")
    return value.strip().lower()


def _skipped_note(skipped: int) -> str:
    return (
        f"Skipped {skipped:,} line{'' if skipped == 1 else 's'} that "
        f"{'isn' if skipped == 1 else 'aren'}'t {'an audit record' if skipped == 1 else 'audit records'} "
        "this version of loupe writes."
    )


def _write_dashboard(logs: Sequence[Path], output: Path, since: datetime | None) -> int:
    # Imported here, so summary and export don't load what the page needs.
    from loupe_scan.dashboard import gather, render_dashboard
    from loupe_scan.output_files import write_text_file

    try:
        data = gather(logs, since=since)
    except OSError as error:
        print(f"loupe: can't read the audit log {error.filename}: {error.strerror or error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        write_text_file(output, render_dashboard(data))
    except OSError as error:
        print(f"loupe: couldn't write {output}: {error.strerror or error}", file=sys.stderr)
        return EXIT_USAGE
    print(f"loupe log: wrote the dashboard of {data.calls:,} call{'' if data.calls == 1 else 's'} to {output}")
    if data.skipped:
        print(f"loupe log: {_skipped_note(data.skipped)}", file=sys.stderr)
    return EXIT_OK


def log_main(argv: Sequence[str], *, now: Callable[[], datetime] = _now) -> int:
    arguments = _build_parser(now).parse_args(argv)
    if arguments.command == "verify":
        try:
            check = verify_chain(arguments.log, head=arguments.head, heads=arguments.heads)
        except OSError as error:
            what = (
                "heads file" if arguments.heads is not None and error.filename == str(arguments.heads) else "audit log"
            )
            print(f"loupe: can't read the {what} {error.filename}: {error.strerror or error}", file=sys.stderr)
            return EXIT_USAGE
        print(chain_text(check), end="", flush=True)
        return EXIT_BROKEN if check.problems else EXIT_OK
    if arguments.command == "dashboard":
        return _write_dashboard(arguments.logs, arguments.output, arguments.since)
    try:
        if arguments.command == "export":
            tally = Tally()
            export(
                read_records(arguments.logs, tally, since=arguments.since),
                sys.stdout,
                as_json=arguments.format == "json",
            )
            sys.stdout.flush()
            if tally.skipped:
                print(f"loupe log: {_skipped_note(tally.skipped)}", file=sys.stderr)
            return EXIT_OK
        summary = summarize(arguments.logs, since=arguments.since)
        if arguments.json:
            print(json.dumps(summary.to_dict(), indent=2, ensure_ascii=True))
        else:
            print(summary_text(summary), end="")
        sys.stdout.flush()
    except OSError as error:
        if isinstance(error, BrokenPipeError):
            # Whatever read the output stopped, as head does. Point stdout at nowhere, so Python's own flush at exit
            # doesn't fail again with a traceback.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            return EXIT_OK
        if error.filename is None:
            print(f"loupe: couldn't write the output: {error.strerror or error}", file=sys.stderr)
        else:
            print(f"loupe: can't read the audit log {error.filename}: {error.strerror or error}", file=sys.stderr)
        return EXIT_USAGE
    return EXIT_OK
