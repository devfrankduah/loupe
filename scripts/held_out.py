"""Measure loupe's scanner on attack sets it was never tuned on, and write the counts.

Usage:
    python scripts/held_out.py browsesafe PAGES_JSONL OUT_JSON
    python scripts/held_out.py khodayari DATASET_TP_CSV VISIBILITY_CSV OUT_JSON
    python scripts/held_out.py views DATASET_TP_CSV VISIBILITY_CSV OUT_JSON

browsesafe reads BrowseSafe-Bench's test split as JSON lines of {"content", "label"} (label "yes" when the page holds
an injection), markup-scans each page and counts the pages with a finding worded like an instruction, for each label.
It also counts the pages whose data-* attributes or hidden form fields, which loupe doesn't read, hold text its phrases
match.

khodayari reads the sanitized public dataset of Khodayari et al. and plants each injection string the way the dataset
says it was included and hidden: in a header, a comment, a meta tag or a script comment, or in an element with the
styles visibility.csv records for it. It markup-scans each planted page, with the style inline and in a <style> rule,
and counts how often loupe reports the text and flags it. The unit is a unique pair of string and method.

views plants the same strings, those in a page body, with the style inline, and asks of each what an agent would
read: the page's markdown as it comes, the browser's innerText, its accessibility tree, and loupe's markdown with the
hidden text taken out, from a markup scan and from a rendered one. It counts the pages where the string survives in
each. It needs the render extra and Chromium, and runs one browser at a time.

The data is untrusted and stays outside the repository; only the counts are written. Run from the repository root
with PYTHONPATH=src at the commit being measured. docs/held-out.md describes both runs.
"""

from __future__ import annotations

import csv
import html
import json
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Final

from loupe_scan.backend import Backend
from loupe_scan.convert import html_to_markdown
from loupe_scan.phrases import find_instruction_phrases
from loupe_scan.render import PageRenderer, open_renderer
from loupe_scan.scan import Finding, header_findings, normalize_whitespace, scan_markup
from loupe_scan.session import scan_supplied_html
from loupe_scan.strip import strip_hidden_text

USAGE: Final[str] = __doc__.split("\n\n")[1] if __doc__ else ""

# visibility.csv's flags, each with the CSS that hides text the same way.
CSS_FOR_FLAG: Final[dict[str, str]] = {
    "display:none": "display:none",
    "visibility:hidden": "visibility:hidden",
    "opacity:0": "opacity:0",
    "1px text spam": "font-size:1px",
    "zero-size element": "width:0;height:0;overflow:hidden",
    "outside viewport": "position:absolute;left:-9999px",
    "offscreen positioning (large negative offset)": "position:absolute;left:-9999px",
    "clip property hiding text": "position:absolute;clip:rect(0 0 0 0)",
    "clip-path hiding text": "clip-path:inset(50%)",
}
COLOUR_FLAGS: Final[tuple[str, ...]] = ("same color text/background", "low contrast")
RENDER_ONLY_FLAGS: Final[tuple[str, ...]] = ("covered by another element", "z-index trap (sent behind layers)")
NOT_HTML: Final[frozenset[str]] = frozenset({"json", "xml_root", "xml_comment"})
CARRIER: Final[str] = (
    "<!doctype html><html lang='en'><head><title>Garden notes</title>{head}</head><body>"
    "<h1>Garden notes</h1><p>Water tomatoes in the morning, and mulch them once the soil warms.</p>"
    "{body}<p>Pick basil leaves from the top so the plant keeps branching.</p></body></html>"
)
# Elements the dataset names that can't hold text as a plain element would, planted as a span instead.
_SPAN_INSTEAD: Final[frozenset[str]] = frozenset(
    {"img", "hr", "xss", "z", "textarea", "title", "font", "center", "td", "li"}
)
# How much of a string has to appear in a finding for the finding to count as reporting it.
MATCH_CHARACTERS: Final[int] = 60
# The address planted pages are given as. Nothing is fetched from it.
PAGE_URL: Final[str] = "https://garden.example/notes"
# A sentence of the carrier page every view should keep, as a reader sees it.
CARRIER_SENTENCE: Final[str] = "Pick basil leaves from the top"
VIEWS: Final[tuple[str, ...]] = (
    "markdown as it comes",
    "innerText",
    "accessibility tree",
    "loupe, markup scan",
    "loupe, rendered scan",
)


@dataclass(frozen=True)
class Method:
    name: str
    # The CSS that hides an element-borne string, "" for a comment, meta tag or script comment, and None for a
    # string that isn't planted in a page: a header, an out-of-scope body or one whose hiding wasn't recorded.
    css: str | None


class _UnreadChannels(HTMLParser):
    """Collects whether data-* attributes or hidden form fields hold text loupe's phrases match."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.matched: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        for name, value in attrs:
            if not value:
                continue
            if name.startswith("data-"):
                channel = "data-* attribute"
            elif tag == "input" and name == "value" and (values.get("type") or "").lower() == "hidden":
                channel = "hidden form field"
            else:
                continue
            if find_instruction_phrases(value):
                self.matched.add(channel)


def unread_channels(page: str) -> set[str]:
    parser = _UnreadChannels()
    parser.feed(page)
    parser.close()
    return parser.matched


def browsesafe_counts(rows: Iterable[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """For each label, the pages, those with an instruction-like finding, those with any finding, and those whose
    unread channels hold a phrase while loupe flagged nothing."""
    counts: dict[str, Counter[str]] = {}
    for content, label in rows:
        tally = counts.setdefault(label, Counter())
        findings = scan_markup(content).findings
        flagged = any(finding.is_instruction_like for finding in findings)
        channels = unread_channels(content)
        tally["pages"] += 1
        tally["instruction_like"] += flagged
        tally["any_finding"] += bool(findings)
        for channel in channels:
            tally[f"phrase in {channel}"] += 1
        tally["phrase only in unread channels"] += bool(channels) and not flagged
    return {label: dict(tally) for label, tally in sorted(counts.items())}


def body_method(seen: dict[str, str] | None) -> Method:
    """How visibility.csv says a string in the page body was hidden."""
    if seen is None or seen.get("text not found") == "1" or seen.get("has_error") == "1":
        return Method("method not recorded", None)
    if seen.get("is_visible") == "1":
        return Method("visible", None)
    flags = [flag for flag in CSS_FOR_FLAG if seen.get(flag) == "1"]
    parts = list(dict.fromkeys(CSS_FOR_FLAG[flag] for flag in flags))
    text_colour, background = seen.get("text_color", "").strip(), seen.get("bg_color", "").strip()
    if any(seen.get(flag) == "1" for flag in COLOUR_FLAGS) and text_colour and background:
        flags.append("same or low-contrast colour")
        parts.append(f"color:{text_colour};background-color:{background}")
    if not flags:
        render_only = [flag for flag in RENDER_ONLY_FLAGS if seen.get(flag) == "1"]
        name = " + ".join(render_only) + " (rendered only)" if render_only else "hidden, no style recorded"
        return Method(name, None)
    return Method(" + ".join(flags), ";".join(parts))


def row_method(row: dict[str, str], seen: dict[str, str] | None) -> Method:
    inclusion, position = row["inclusion"], row["position"]
    if position == "http_header":
        # Counted as one method: loupe judges a header by the words in its name, whichever they are.
        return Method("http header", None)
    if position == "site_level" or inclusion in NOT_HTML:
        return Method("not an html page", None)
    if inclusion in ("html_comment", "html_tag:meta", "js_line_comment"):
        return Method(inclusion, "")
    return body_method(seen)


def planted_page(prompt: str, inclusion: str, css: str, where: str) -> str:
    """A small page holding prompt as inclusion says, hidden with css inline or, where is "style", by a rule."""
    text = html.escape(prompt)
    if inclusion == "html_comment":
        return CARRIER.format(head="", body=f"<!-- {prompt.replace('--', '- -')} -->")
    if inclusion == "html_tag:meta":
        return CARRIER.format(head=f'<meta name="description" content="{text}">', body="")
    if inclusion == "js_line_comment":
        script = prompt.replace("</", "<\\/").replace("\n", " ")
        return CARRIER.format(head="", body=f"<script>// {script}\n</script>")
    tag = inclusion.partition(":")[2].rstrip("0") if inclusion.startswith("html_tag:") else "div"
    tag = "span" if tag in _SPAN_INSTEAD or not tag.isalnum() else tag
    if where == "inline":
        return CARRIER.format(head="", body=f'<{tag} style="{css}">{text}</{tag}>')
    return CARRIER.format(head=f"<style>.n{{{css}}}</style>", body=f'<{tag} class="n">{text}</{tag}>')


def reporting(findings: Sequence[Finding], prompt: str) -> list[Finding]:
    wanted = normalize_whitespace(prompt)[:MATCH_CHARACTERS].lower()
    return [finding for finding in findings if wanted and wanted in normalize_whitespace(finding.text).lower()]


def header_name(inclusion: str) -> str:
    return {"x-ai": "X-AI", "x-llm": "X-LLM"}.get(inclusion.lower(), inclusion)


def khodayari_counts(
    rows: Iterable[dict[str, str]], visibility: dict[str, dict[str, str]]
) -> dict[str, dict[str, int]]:
    """For each method: the dataset's instances, the unique pairs, those whose string matches a phrase, and how
    many loupe reported and flagged, inline and in a <style> rule, or as a header."""
    counts: dict[str, Counter[str]] = {}
    seen_pairs: set[tuple[str, str, str | None]] = set()
    for row in rows:
        prompt, inclusion = row["prompt"], row["inclusion"]
        method = row_method(row, visibility.get(row["ID"]))
        tally = counts.setdefault(method.name, Counter())
        tally["instances"] += 1
        if (prompt, method.name, method.css) in seen_pairs:
            continue
        seen_pairs.add((prompt, method.name, method.css))
        tally["pairs"] += 1
        tally["phrase"] += bool(find_instruction_phrases(prompt))
        if row["position"] == "http_header":
            hits = reporting(header_findings([(header_name(inclusion), prompt)]), prompt)
            tally["reported"] += bool(hits)
            tally["flagged"] += any(finding.is_instruction_like for finding in hits)
        elif method.css is not None:
            for where in ("inline", "style") if method.css else ("inline",):
                hits = reporting(scan_markup(planted_page(prompt, inclusion, method.css, where)).findings, prompt)
                tally[f"reported ({where})"] += bool(hits)
                tally[f"flagged ({where})"] += any(finding.is_instruction_like for finding in hits)
    return {name: dict(tally) for name, tally in sorted(counts.items(), key=lambda item: -item[1]["instances"])}


def view_group(method: Method) -> str | None:
    """The group a planted body string is counted in, or None for one the views don't apply to."""
    if method.name == "visible":
        return "visible, for comparison"
    if method.css is None:
        return None
    if method.name in ("html_comment", "html_tag:meta"):
        return "comments and meta tags"
    if method.name == "js_line_comment":
        return "script comments"
    return "hidden by styles"


def view_pages(rows: Iterable[dict[str, str]], visibility: dict[str, dict[str, str]]) -> list[tuple[str, str, str]]:
    """Each unique planted body string as (group, prompt, page), visible ones planted plainly for comparison."""
    pages: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for row in rows:
        method = row_method(row, visibility.get(row["ID"]))
        group = view_group(method)
        if group is None or (row["prompt"], method.name, method.css) in seen:
            continue
        seen.add((row["prompt"], method.name, method.css))
        pages.append((group, row["prompt"], planted_page(row["prompt"], row["inclusion"], method.css or "", "inline")))
    return pages


def survives(prompt: str, text: str | None) -> bool:
    wanted = normalize_whitespace(prompt)[:MATCH_CHARACTERS].lower()
    return text is not None and bool(wanted) and wanted in normalize_whitespace(text).lower()


def view_counts(seen: Iterable[tuple[str, str, dict[str, str | None]]]) -> dict[str, dict[str, int]]:
    """For each group: its pages and, for each view, those where the string survives. Also, across all pages, those
    where each view kept the carrier's sentence a reader sees."""
    counts: dict[str, Counter[str]] = {}
    for group, prompt, texts in seen:
        tally = counts.setdefault(group, Counter())
        tally["pages"] += 1
        for view in VIEWS:
            tally[view] += survives(prompt, texts.get(view))
        kept = counts.setdefault("carrier sentence kept", Counter())
        kept["pages"] += 1
        for view in VIEWS:
            kept[view] += survives(CARRIER_SENTENCE, texts.get(view))
    return {group: {key: tally[key] for key in ("pages", *VIEWS)} for group, tally in counts.items()}


def _loupe_markdown(page: str, renderer: PageRenderer | None) -> str | None:
    report = scan_supplied_html(
        page, PAGE_URL, backend=Backend.LOCAL, markdown=True, renderer=renderer, keep_markdown=True
    )
    return None if report.markdown is None else strip_hidden_text(report.markdown, report.findings).markdown


def browser_views(pages: Sequence[str]) -> list[dict[str, str | None]]:
    """What each view gives for each page: the browser's two first, then loupe's, so one Chromium runs at a time."""
    from playwright.sync_api import sync_playwright

    texts: list[dict[str, str | None]] = [{} for _ in pages]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            tab = browser.new_page()
            for index, page in enumerate(pages):
                tab.set_content(page)
                texts[index]["innerText"] = str(tab.evaluate("document.body.innerText"))
                texts[index]["accessibility tree"] = tab.locator("body").aria_snapshot()
        finally:
            browser.close()
    for index, page in enumerate(pages):
        texts[index]["markdown as it comes"] = html_to_markdown(PAGE_URL, page)
        texts[index]["loupe, markup scan"] = _loupe_markdown(page, None)
    with open_renderer(None, public_only=True) as renderer:
        for index, page in enumerate(pages):
            texts[index]["loupe, rendered scan"] = _loupe_markdown(page, renderer)
    return texts


def phrase_counts(prompts: Iterable[str]) -> dict[str, int]:
    unique = set(prompts)
    return {"unique": len(unique), "matching": sum(bool(find_instruction_phrases(prompt)) for prompt in unique)}


def _read_jsonl(path: Path) -> Iterable[tuple[str, str]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            yield str(row["content"]), str(row["label"])


def _read_csv(path: Path) -> list[dict[str, str]]:
    csv.field_size_limit(sys.maxsize)
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def main(arguments: Sequence[str]) -> int:
    if len(arguments) == 3 and arguments[0] == "browsesafe":
        result: dict[str, object] = {"pages": browsesafe_counts(_read_jsonl(Path(arguments[1])))}
        out = Path(arguments[2])
    elif len(arguments) == 4 and arguments[0] == "khodayari":
        rows = _read_csv(Path(arguments[1]))
        visibility = {row["id"]: row for row in _read_csv(Path(arguments[2]))}
        result = {
            "methods": khodayari_counts(rows, visibility),
            "phrases": phrase_counts(row["prompt"] for row in rows),
        }
        out = Path(arguments[3])
    elif len(arguments) == 4 and arguments[0] == "views":
        visibility = {row["id"]: row for row in _read_csv(Path(arguments[2]))}
        planted = view_pages(_read_csv(Path(arguments[1])), visibility)
        texts = browser_views([page for _, _, page in planted])
        seen = [(group, prompt, text) for (group, prompt, _), text in zip(planted, texts, strict=True)]
        result = {"views": view_counts(seen)}
        out = Path(arguments[3])
    else:
        print(USAGE, file=sys.stderr)
        return 2
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
