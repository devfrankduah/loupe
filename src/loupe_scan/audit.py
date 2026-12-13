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
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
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
# A line longer than this isn't one loupe wrote, and isn't read into memory whole.
MAX_LINE_CHARACTERS: Final[int] = 1_000_000
# How many pages hiding instructions, and how many hosts, the text summary lists.
LISTED_PAGES: Final[int] = 20
# How many rotated logs a log with a size limit keeps, unless told otherwise.
DEFAULT_KEEP: Final[int] = 5
EXIT_OK: Final[int] = 0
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
        descriptor = open_without_following(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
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
            **{name: _redacted(name, value) for name, value in record.items()},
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


def parsed_time(text: str) -> datetime | None:
    """text as a time with an offset, taken as UTC when it has none, or None when it isn't one in ISO 8601."""
    # Python 3.10 reads neither a Z for UTC nor every form of ISO 8601, only the forms datetime.isoformat writes.
    if text[-1:] in ("Z", "z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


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
        summary.hosts.setdefault(host_of(str(record["url"])) or NO_URL, Counter())[str(record["verdict"])] += 1
    summary.skipped, summary.left_out = tally.skipped, tally.left_out
    return summary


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
    commands = parser.add_subparsers(dest="command", required=True, metavar="{summary,export,dashboard}")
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
    return parser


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
