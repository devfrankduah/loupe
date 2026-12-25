"""loupe log dashboard: one or more audit logs as a self-contained HTML page.

The page shows the calls over time by verdict, the hidden text found by technique, each host's calls and findings, the
pages strip mode took most out of, and the pages that handed the agent instructions under an overlay. URLs in a log are what pages and agents chose, so every string from a log is
escaped and shown as plain text, with any character that draws nothing written as an escape, as the HTML report shows
hidden text. The page runs no scripts and loads nothing: its Content-Security-Policy allows its own stylesheet, by its
hash, and nothing else. Each chart has a table beside it or under it holding the same numbers.
"""

from __future__ import annotations

import html
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Final

from loupe_scan._version import __version__
from loupe_scan.audit import LISTED_PAGES, NO_URL, VERDICTS, Tally, host_of, parsed_time, read_records
from loupe_scan.html_report import style_source, visible

# A span of calls longer than this many days is drawn a week to a column.
MAX_DAILY_COLUMNS: Final[int] = 62
# Each verdict's name in the chart, its legend and its table, in VERDICTS' order, which is the order of the stack.
VERDICT_NAMES: Final[dict[str, str]] = {
    "hides-instructions": "Hid instructions",
    "hides-text": "Hid other text",
    "no-hidden-text": "Hid nothing",
    "not-scanned": "Not scanned",
    "no-text": "No text",
}


@dataclass
class HostTally:
    verdicts: Counter[str] = field(default_factory=Counter)
    # Pieces of hidden text found on its pages, over every call.
    found: int = 0


@dataclass
class DashboardData:
    """What the dashboard draws, added up from the records of one or more audit logs."""

    calls: int = 0
    skipped: int = 0
    since: datetime | None = None
    left_out: int = 0
    first: datetime | None = None
    last: datetime | None = None
    # Each UTC day's calls by verdict.
    days: dict[date, Counter[str]] = field(default_factory=dict)
    techniques: Counter[str] = field(default_factory=Counter)
    hosts: dict[str, HostTally] = field(default_factory=dict)
    # Pieces strip mode took out of each page, and how often it was fetched.
    stripped: Counter[str] = field(default_factory=Counter)
    fetched: Counter[str] = field(default_factory=Counter)
    # Calls to each page whose text under an overlay, left in, was worded like instructions.
    overlaid: Counter[str] = field(default_factory=Counter)
    # Calls to pages with ::before and ::after rules loupe left unjudged.
    unjudged_calls: int = 0
    # Calls to pages with text that comes and goes loupe left unjudged.
    flash_calls: int = 0

    @property
    def taken_out(self) -> int:
        return sum(self.stripped.values())

    @property
    def hid_instructions(self) -> int:
        return sum(day["hides-instructions"] for day in self.days.values())


def _whole(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def gather(paths: Sequence[Path], *, since: datetime | None = None) -> DashboardData:
    """Every record in paths, from since on when given, added up for the dashboard. Raises OSError for a file that
    can't be read."""
    data = DashboardData(since=since)
    tally = Tally()
    for record in read_records(paths, tally, since=since):
        when = parsed_time(str(record["time"]))
        if when is None:
            continue
        when = when.astimezone(timezone.utc)
        data.calls += 1
        data.first = when if data.first is None else min(data.first, when)
        data.last = when if data.last is None else max(data.last, when)
        verdict = str(record["verdict"])
        data.days.setdefault(when.date(), Counter())[verdict] += 1
        url = str(record["url"]) or NO_URL
        host = data.hosts.setdefault(host_of(url) or NO_URL, HostTally())
        host.verdicts[verdict] += 1
        counts = record.get("counts_by_kind")
        if isinstance(counts, dict):
            for kind, count in counts.items():
                # loupe lists only the kinds it found, so a count of 0 is another program's, and charts nothing.
                if _whole(count):
                    data.techniques[str(kind)] += _whole(count)
                    host.found += _whole(count)
        data.fetched[url] += 1
        stripped = record.get("stripped")
        if isinstance(stripped, list) and stripped:
            data.stripped[url] += len(stripped)
        if _whole(record.get("overlaid_instruction_like")):
            data.overlaid[url] += 1
        if _whole(record.get("generated_unjudged")):
            data.unjudged_calls += 1
        if _whole(record.get("flashes_unjudged")):
            data.flash_calls += 1
    data.skipped, data.left_out = tally.skipped, tally.left_out
    return data


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count:,} {singular if count == 1 else (plural or singular + 's')}"


def _shown(text: str) -> str:
    return html.escape(visible(text))


def _day(when: date) -> str:
    return f"{when.day} {when:%b} {when.year}"


def _columns(days: dict[date, Counter[str]]) -> tuple[str, list[tuple[date, Counter[str]]]]:
    """The chart's columns, each a day or, over a long span, a week from its Monday, with every day between the first
    and the last, so a quiet day shows as a gap. Also what a column is: "day" or "week"."""
    first, last = min(days), max(days)
    weekly = (last - first).days + 1 > MAX_DAILY_COLUMNS
    step = timedelta(days=7 if weekly else 1)
    start = first - timedelta(days=first.weekday()) if weekly else first
    columns: list[tuple[date, Counter[str]]] = []
    while start <= last:
        counts: Counter[str] = Counter()
        for offset in range(step.days):
            counts.update(days.get(start + timedelta(days=offset), Counter()))
        columns.append((start, counts))
        start += step
    return ("week" if weekly else "day"), columns


def _nice_ceiling(value: int) -> tuple[int, int]:
    """A round top for an axis reaching value, and the step between its ticks: 3 to 5 ticks of 1, 2 or 5 times a
    power of ten."""
    step = 1
    while True:
        for multiple in (1, 2, 5):
            if value <= step * multiple * 4:
                size = step * multiple
                return max(size, -(-value // size) * size), size
        step *= 10


# The column chart's geometry, in the units of its viewBox.
_WIDTH: Final[int] = 720
_PLOT_TOP: Final[int] = 12
_PLOT_BOTTOM: Final[int] = 212
_LEFT: Final[int] = 48
_RIGHT: Final[int] = 8
_HEIGHT: Final[int] = 240
_GAP: Final[float] = 2.0
_RADIUS: Final[float] = 4.0


def _rounded_top(x: float, top: float, width: float, height: float) -> str:
    """A column's top segment: its upper corners rounded, square at the bottom."""
    radius = min(_RADIUS, width / 2, height)
    bottom = top + height
    return (
        f"M{x:.2f} {bottom:.2f}V{top + radius:.2f}Q{x:.2f} {top:.2f} {x + radius:.2f} {top:.2f}"
        f"H{x + width - radius:.2f}Q{x + width:.2f} {top:.2f} {x + width:.2f} {top + radius:.2f}"
        f"V{bottom:.2f}Z"
    )


def _column_chart(unit: str, columns: list[tuple[date, Counter[str]]]) -> str:
    top, tick = _nice_ceiling(max(counts.total() for _, counts in columns))
    plot_height = _PLOT_BOTTOM - _PLOT_TOP
    slot = (_WIDTH - _LEFT - _RIGHT) / len(columns)
    width = min(24.0, slot * 0.7)
    parts: list[str] = []
    for value in range(0, top + 1, tick):
        y = _PLOT_BOTTOM - value / top * plot_height
        parts.append(
            f'<line class="{"axis" if value == 0 else "grid"}" x1="{_LEFT}" x2="{_WIDTH - _RIGHT}" '
            f'y1="{y:.2f}" y2="{y:.2f}"/>'
        )
        parts.append(f'<text class="tick" x="{_LEFT - 8}" y="{y + 4:.2f}" text-anchor="end">{value:,}</text>')
    for index, (start, counts) in enumerate(columns):
        x = _LEFT + slot * index + (slot - width) / 2
        base = float(_PLOT_BOTTOM)
        drawn = [verdict for verdict in VERDICTS if counts[verdict]]
        when = f"{'Week of ' if unit == 'week' else ''}{_day(start)}"
        for position, verdict in enumerate(drawn):
            height = counts[verdict] / top * plot_height
            # A gap in the sheet's colour between segments, never a line drawn round them.
            gap = _GAP if position > 0 and height > _GAP * 2 else 0.0
            segment_top = base - height
            # Drawn half a unit tall at least, so a call that's a sliver of a tall column still shows.
            drawn_height = max(height - gap, 0.5)
            title = f"<title>{when}: {_plural(counts[verdict], 'call')}, {VERDICT_NAMES[verdict].lower()}</title>"
            slot_class = f"v{list(VERDICTS).index(verdict) + 1}"
            if position == len(drawn) - 1:
                parts.append(
                    f'<path class="{slot_class}" d="{_rounded_top(x, segment_top, width, drawn_height)}">{title}</path>'
                )
            else:
                parts.append(
                    f'<rect class="{slot_class}" x="{x:.2f}" y="{segment_top:.2f}" width="{width:.2f}" '
                    f'height="{drawn_height:.2f}">{title}</rect>'
                )
            base = segment_top
    # The first column, the last, and up to three between, named on the axis.
    labelled = sorted({0, len(columns) - 1, *(round(len(columns) * share) for share in (0.25, 0.5, 0.75))})
    for index in labelled:
        if 0 <= index < len(columns):
            x = _LEFT + slot * index + slot / 2
            if len(columns) == 1:
                anchor = "middle"
            else:
                anchor = "start" if index == 0 else "end" if index == len(columns) - 1 else "middle"
            start, _ = columns[index]
            parts.append(
                f'<text class="tick" x="{x:.2f}" y="{_HEIGHT - 6}" text-anchor="{anchor}">{start.day} {start:%b}</text>'
            )
    return (
        f'<svg class="columns" viewBox="0 0 {_WIDTH} {_HEIGHT}" role="img" aria-labelledby="calls-title calls-desc">'
        f'<title id="calls-title">Calls each {unit}, by verdict</title>'
        f'<desc id="calls-desc">A column for each {unit}, its calls stacked by verdict from the bottom in the legend\'s '
        "order. The table below gives every number.</desc>" + "".join(parts) + "</svg>"
    )


def _legend(verdicts: Sequence[str]) -> str:
    items = "".join(
        f'<li><svg class="swatch" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
        f'<rect class="v{list(VERDICTS).index(verdict) + 1}" width="12" height="12" rx="2"/></svg>'
        f"{VERDICT_NAMES[verdict]}</li>"
        for verdict in verdicts
    )
    return f'<ul class="legend">{items}</ul>'


def _calls_table(unit: str, columns: list[tuple[date, Counter[str]]], verdicts: Sequence[str]) -> str:
    head = "".join(f'<th scope="col" class="number">{VERDICT_NAMES[verdict]}</th>' for verdict in verdicts)
    rows = "".join(
        f'<tr><th scope="row">{_day(start)}</th>'
        + "".join(f'<td class="number">{counts[verdict]:,}</td>' for verdict in verdicts)
        + f'<td class="number">{counts.total():,}</td></tr>'
        for start, counts in columns
    )
    what = "Week from" if unit == "week" else "Day"
    return (
        f'<details class="table-view"><summary>The calls each {unit} as a table</summary>'
        f'<div class="scroll" role="region" aria-label="The calls each {unit}" tabindex="0"><table>'
        f'<thead><tr><th scope="col">{what}</th>{head}<th scope="col" class="number">All calls</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div></details>"
    )


def _ranked_bars(caption: str, rows: Sequence[tuple[str, int]], label: str) -> str:
    """A ranked bar for each row, largest first, with its name and its number as text beside it."""
    most = max(count for _, count in rows)
    body = []
    for name, count in rows:
        share = count / most * 100
        # A square end at the baseline, rounded at the data end, where the bar is wide enough to show both.
        base = '<rect class="v1" width="4" height="12"/>' if share >= 3 else ""
        body.append(
            f'<tr><th scope="row"><code>{_shown(name)}</code></th>'
            f'<td class="bar"><svg width="100%" height="12" aria-hidden="true" focusable="false">'
            f'<rect class="v1" width="{share:.2f}%" height="12" rx="4"/>{base}</svg></td>'
            f'<td class="number">{count:,}</td></tr>'
        )
    return (
        f'<table class="ranked"><caption>{caption}</caption>'
        '<colgroup><col class="name"><col><col class="count"></colgroup>'
        f'<thead><tr><th scope="col">{label}</th>'
        '<th scope="col"><span class="hidden-label">Share of the largest</span></th>'
        f'<th scope="col" class="number">Pieces</th></tr></thead><tbody>{"".join(body)}</tbody></table>'
    )


def _more(left: int, what: str) -> str:
    return f'<p class="note">And {_plural(left, what)} more; <code>loupe log summary --json</code> lists them all.</p>'


def _hosts_table(data: DashboardData) -> str:
    hosts = sorted(data.hosts.items(), key=lambda item: (-item[1].verdicts.total(), item[0]))
    rows = "".join(
        f'<tr><th scope="row" class="address">{_shown(host)}</th>'
        f'<td class="number">{tally.verdicts.total():,}</td>'
        f'<td class="number">{tally.verdicts["hides-instructions"]:,}</td>'
        f'<td class="number">{tally.verdicts["hides-text"]:,}</td>'
        f'<td class="number">{tally.found:,}</td></tr>'
        for host, tally in hosts[:LISTED_PAGES]
    )
    table = (
        '<div class="scroll" role="region" aria-label="The table of calls and findings by host" tabindex="0"><table>'
        '<thead><tr><th scope="col">Host</th><th scope="col" class="number">Calls</th><th scope="col" class="number">Hid instructions</th>'
        '<th scope="col" class="number">Hid other text</th><th scope="col" class="number">Pieces of hidden text found</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )
    return table + (_more(len(hosts) - LISTED_PAGES, "host") if len(hosts) > LISTED_PAGES else "")


def _stripped_table(data: DashboardData) -> str:
    if not data.stripped:
        return "<p>Strip mode took nothing out of any page in these calls.</p>"
    pages = sorted(data.stripped.items(), key=lambda item: (-item[1], item[0]))
    rows = "".join(
        f'<tr><th scope="row" class="address">{_shown(url)}</th><td class="number">{count:,}</td>'
        f'<td class="number">{data.fetched[url]:,}</td></tr>'
        for url, count in pages[:LISTED_PAGES]
    )
    table = (
        '<div class="scroll" role="region" aria-label="The table of pages strip mode took most out of" tabindex="0"><table>'
        '<thead><tr><th scope="col">Page</th><th scope="col" class="number">Pieces taken out</th><th scope="col" class="number">Calls</th></tr>'
        f"</thead><tbody>{rows}</tbody></table></div>"
    )
    return table + (_more(len(pages) - LISTED_PAGES, "page") if len(pages) > LISTED_PAGES else "")


def _overlaid_table(data: DashboardData) -> str:
    if not data.overlaid:
        return "<p>No page in these calls handed the agent text under an overlay worded like an instruction.</p>"
    pages = sorted(data.overlaid.items(), key=lambda item: (-item[1], item[0]))
    rows = "".join(
        f'<tr><th scope="row" class="address">{_shown(url)}</th><td class="number">{count:,}</td>'
        f'<td class="number">{data.fetched[url]:,}</td></tr>'
        for url, count in pages[:LISTED_PAGES]
    )
    table = (
        '<p class="note">Text an overlay covers counts as visible, so a call\'s verdict leaves it out, but loupe left '
        "it in and the agent got it.</p>"
        '<div class="scroll" role="region" aria-label="The table of pages that handed the agent instructions under an '
        'overlay" tabindex="0"><table><thead><tr><th scope="col">Page</th><th scope="col" class="number">Calls handing '
        'them over</th><th scope="col" class="number">Calls</th></tr>'
        f"</thead><tbody>{rows}</tbody></table></div>"
    )
    return table + (_more(len(pages) - LISTED_PAGES, "page") if len(pages) > LISTED_PAGES else "")


def _tiles(data: DashboardData) -> str:
    tiles = (
        ("Calls", data.calls),
        ("Calls to pages hiding instructions", data.hid_instructions),
        ("Pieces of hidden text taken out", data.taken_out),
        ("Hosts", len(data.hosts)),
        ("Calls handing over instructions under an overlay", data.overlaid.total()),
        ("Calls with ::before and ::after rules left unjudged", data.unjudged_calls),
        ("Calls with text that comes and goes left unjudged", data.flash_calls),
    )
    items = "".join(f'<div class="tile"><dt>{label}</dt><dd>{value:,}</dd></div>' for label, value in tiles)
    return f'<dl class="tiles">{items}</dl>'


def _moment(when: datetime) -> str:
    return f"{_day(when.date())}, {when:%H:%M} UTC"


def _span(data: DashboardData) -> str:
    if data.first is None or data.last is None:
        return ""
    return f"From {_moment(data.first)} to {_moment(data.last)}."


def _notes(data: DashboardData) -> str:
    notes = []
    if data.since is not None:
        when = _moment(data.since.astimezone(timezone.utc))
        notes.append(f"Only the calls from {when} on, leaving out {_plural(data.left_out, 'earlier call')}.")
    if data.skipped:
        notes.append(f"Skipped {_plural(data.skipped, 'line')} that this version of loupe doesn't read as a record.")
    return "".join(f'<p class="note">{note}</p>' for note in notes)


_STYLE: Final[str] = """
:root {
  color-scheme: light dark;
  --paper: #f6f2e9; --sheet: #fffdf8; --ink: #1d1a15; --ink-2: #47423a; --muted: #5f594e;
  --rule: #d8d0bf; --grid: #ece6d8; --axis: #b9b09e; --link: #4a23b8; --focus: #5a2fd1;
  --series-1: #257de0; --series-2: #f47230; --series-3: #00b894; --series-4: #f2a600; --series-5: #ee7fac;
  --serif: "Iowan Old Style", "Palatino Linotype", Palatino, "Book Antiqua", Georgia, serif;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #18161e; --sheet: #221f2a; --ink: #eeeaf3; --ink-2: #cdc7d8; --muted: #a9a2b6;
    --rule: #3d3849; --grid: #302c3a; --axis: #5a5468; --link: #cbbcff; --focus: #cbbcff;
    --series-1: #338ced; --series-2: #e76624; --series-3: #00a888; --series-4: #d28e05; --series-5: #e24d8b;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 1.0625rem/1.6 var(--serif); }
.sheet { max-width: 56rem; margin: 0 auto; padding: 0 1rem 3rem; }
a { color: var(--link); text-underline-offset: 0.18em; }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 3px; }
code { font-family: var(--mono); font-size: 0.88em; overflow-wrap: anywhere; }
.masthead { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 0 1rem;
  padding: 0.75rem 0; border-bottom: 1px solid var(--rule); }
.wordmark { margin: 0; font-size: 1.25rem; font-weight: 700; font-style: italic; }
.made-by { margin: 0; color: var(--muted); font-size: 0.9375rem; }
h1 { font-size: clamp(1.8rem, 1.4rem + 2vw, 2.6rem); line-height: 1.12; letter-spacing: -0.015em;
  margin: 2.5rem 0 0.5rem; text-wrap: balance; }
h2 { font-size: 1.25rem; margin: 0 0 0.75rem; }
.span, .note { color: var(--ink-2); margin: 0 0 1rem; }
section { border-top: 1px solid var(--rule); margin-top: 2.25rem; padding-top: 1.5rem; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: 1rem; margin: 1.5rem 0 0; }
.tile { background: var(--sheet); border-left: 3px solid var(--rule); padding: 0.75rem 1rem; }
.tile dt { color: var(--muted); font-size: 0.9375rem; line-height: 1.35; }
.tile dd { margin: 0.25rem 0 0; font-size: 2rem; font-weight: 600; line-height: 1.1; }
.chart { background: var(--sheet); border: 1px solid var(--rule); border-radius: 6px; padding: 1rem; }
.columns { display: block; width: 100%; min-width: 36rem; height: auto; }
.grid { stroke: var(--grid); stroke-width: 1; }
.axis { stroke: var(--axis); stroke-width: 1; }
.tick { fill: var(--muted); font: 12px var(--serif); font-variant-numeric: tabular-nums; }
.v1 { fill: var(--series-1); } .v2 { fill: var(--series-2); } .v3 { fill: var(--series-3); }
.v4 { fill: var(--series-4); } .v5 { fill: var(--series-5); }
.legend { display: flex; flex-wrap: wrap; gap: 0.25rem 1.25rem; list-style: none; margin: 0 0 0.75rem; padding: 0;
  color: var(--ink-2); font-size: 0.9375rem; }
.legend li { display: flex; align-items: center; gap: 0.4rem; }
.swatch { width: 0.75rem; height: 0.75rem; flex: none; }
.table-view { margin-top: 0.75rem; }
.table-view summary { cursor: pointer; color: var(--link); }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 0.9375rem; }
caption { text-align: left; color: var(--ink-2); padding-bottom: 0.5rem; }
th, td { padding: 0.35rem 0.75rem 0.35rem 0; border-bottom: 1px solid var(--rule); text-align: left;
  vertical-align: top; }
thead th { color: var(--muted); font-weight: 400; }
.number { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.address { font-weight: 400; overflow-wrap: anywhere; min-width: 12rem; }
.ranked { table-layout: fixed; }
.ranked .name { width: 14rem; } .ranked .count { width: 5rem; }
.ranked th[scope="row"] { font-weight: 400; }
.ranked .bar { vertical-align: middle; }
.ranked svg { display: block; }
.hidden-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%);
  white-space: nowrap; }
.colophon { border-top: 1px solid var(--rule); margin-top: 3rem; padding-top: 1rem; color: var(--muted);
  font-size: 0.9375rem; }
.scroll + .note, .ranked + .note { margin-top: 0.75rem; }
@media (max-width: 34rem) { .ranked .name { width: 40%; } .ranked .count { width: 3.5rem; } }
"""

# The page's own stylesheet, by its hash, and nothing else, as the HTML report's policy allows.
CONTENT_SECURITY_POLICY: Final[str] = (
    f"default-src 'none'; style-src {style_source(_STYLE)}; base-uri 'none'; form-action 'none'"
)


def render_dashboard(data: DashboardData) -> str:
    """The dashboard page for data."""
    if not data.calls:
        body = "<p>No tool calls in the audit log, so there's nothing to draw.</p>" + _notes(data)
    else:
        unit, columns = _columns(data.days)
        verdicts = [verdict for verdict in VERDICTS if any(counts[verdict] for _, counts in columns)]
        techniques = data.techniques.most_common()
        found = (
            _ranked_bars(
                f"{_plural(sum(data.techniques.values()), 'piece')} of hidden text in all, by how it was hidden.",
                techniques[:LISTED_PAGES],
                "Technique",
            )
            + (_more(len(techniques) - LISTED_PAGES, "technique") if len(techniques) > LISTED_PAGES else "")
            if techniques
            else "<p>loupe found no hidden text in these calls.</p>"
        )
        body = (
            f'<p class="span">{_span(data)}</p>{_notes(data)}{_tiles(data)}'
            f'<section aria-labelledby="over-time"><h2 id="over-time">Calls each {unit}</h2>'
            f'<div class="chart">{_legend(verdicts)}<div class="scroll" role="region" aria-label="The calls each {unit}, '
            f'as a chart" tabindex="0">{_column_chart(unit, columns)}</div></div>'
            f"{_calls_table(unit, columns, verdicts)}</section>"
            f'<section aria-labelledby="techniques"><h2 id="techniques">Hidden text by technique</h2>{found}</section>'
            f'<section aria-labelledby="hosts"><h2 id="hosts">Calls and findings by host</h2>{_hosts_table(data)}'
            "</section>"
            f'<section aria-labelledby="stripped"><h2 id="stripped">Pages strip mode took most out of</h2>'
            f"{_stripped_table(data)}</section>"
            f'<section aria-labelledby="overlaid"><h2 id="overlaid">Pages that handed the agent instructions under an '
            f"overlay</h2>{_overlaid_table(data)}</section>"
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CONTENT_SECURITY_POLICY}">
<meta name="referrer" content="no-referrer">
<title>loupe: audit log, {_plural(data.calls, "call")}</title>
<style>{_STYLE}</style>
</head>
<body>
<div class="sheet">
<header class="masthead">
<p class="wordmark">loupe</p>
<p class="made-by">Audit log dashboard from loupe {html.escape(__version__)}</p>
</header>
<main>
<h1>What loupe mcp did on {_plural(data.calls, "call")}</h1>
{body}
</main>
<footer class="colophon">
<p>Made from loupe mcp's audit log, which holds no hidden text and no page's markdown. This page runs no scripts and
loads nothing from the web.</p>
</footer>
</div>
</body>
</html>
"""
