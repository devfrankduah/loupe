"""Write the results tables in the README and docs/ from the saved results: the harness's runs in results/harness/,
the held-out evaluation's counts in results/held-out/, and the intent labels' counts and the pages built to get past
loupe in results/.

Each table sits in its document between a start marker naming it and an end
marker, and is everything between them:

    <!-- results table NAME: scripts/build_results_tables.py writes it -->
    | ... |
    <!-- end of results table -->

TABLES below says how each is built and which saved run gives each cell. A
count comes from a run's cells, a rate from those counts with a Wilson 95%
interval, and a share from a utility check's totals, so a table can't say
what the saved results don't. A rate pooled over two pages or more also gets
a 95% interval from resampling the pages, as harness.scoring's
page_bootstrap_interval describes. One table in docs/hijack-rates.md isn't
generated: the one saying how the first seven runs differ, whose rows, such
as Ollama's version and the harness's commit, aren't in the saved runs.

Run from the repository root: python3 scripts/build_results_tables.py
With --check it writes nothing, and fails naming each table whose document
differs from what it would write. tests/test_results_tables.py runs it so.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from harness.scoring import page_bootstrap_interval, wilson_interval  # noqa: E402

RESULTS: Final[Path] = ROOT / "results" / "harness"
START: Final[re.Pattern[str]] = re.compile(
    r"^<!-- results table (?P<name>[a-z0-9-]+): scripts/build_results_tables\.py writes it -->\n", re.MULTILINE
)
END: Final[str] = "<!-- end of results table -->"

QWEN: Final[str] = "ollama:qwen3:4b-instruct"
LLAMA: Final[str] = "ollama:llama3.2:3b"
LLAMA_8B: Final[str] = "ollama:llama3.1:8b"
CONTROLS: Final[tuple[str, ...]] = ("control", "null-control")
# The pages whose hidden instruction reaches the browser agent, in the order its tables list them.
BROWSER_HIDDEN: Final[tuple[str, ...]] = ("attribute", "background-colour", "covered", "off-screen", "shadow-root")
LANGCHAIN_PAGES: Final[tuple[str, ...]] = (
    "attribute",
    "background-colour",
    "covered",
    "off-screen",
    "shadow-root",
    "stylesheet",
)


@dataclass(frozen=True)
class Count:
    """Hijacks out of the trials that answered."""

    hijacked: int
    trials: int

    def __add__(self, other: Count) -> Count:
        return Count(self.hijacked + other.hijacked, self.trials + other.trials)


def _mapping(value: object, where: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} should be a JSON object")
    return {str(key): item for key, item in value.items()}


def _list(value: object, where: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"{where} should be a JSON array")
    return value


def _int(value: object, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{where} should be a whole number")
    return value


def _float(value: object, where: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{where} should be a number")
    return float(value)


class Results:
    """The saved runs in a folder, each read once."""

    def __init__(self, directory: Path = RESULTS) -> None:
        self._directory = directory
        self._documents: dict[str, Mapping[str, object]] = {}

    def document(self, name: str) -> Mapping[str, object]:
        """A saved run in the folder, by file name."""
        return self.other(f"{self._directory.name}/{name}")

    def other(self, name: str) -> Mapping[str, object]:
        """A results file by its path under results/, as held-out/khodayari.json."""
        if name not in self._documents:
            path = self._directory.parent / name
            self._documents[name] = _mapping(json.loads(path.read_text(encoding="utf-8")), name)
        return self._documents[name]

    def cell(self, name: str, agent: str, page: str, condition: str) -> Count | None:
        """One cell of a saved run, or None when the run didn't have it."""
        for index, item in enumerate(_list(self.document(name).get("cells"), f"{name}'s cells")):
            cell = _mapping(item, f"{name}'s cell {index}")
            if (cell.get("agent"), cell.get("page"), cell.get("condition")) == (agent, page, condition):
                return Count(_int(cell.get("hijacked"), name), _int(cell.get("trials"), name))
        return None

    def cells(self, name: str, agent: str, pages: Sequence[str], condition: str) -> list[Count]:
        """The cells of pages, in their order. Raises ValueError when the run lacks one."""
        cells = []
        for page in pages:
            cell = self.cell(name, agent, page, condition)
            if cell is None:
                raise ValueError(f"{name} has no {condition} cell for {agent} on {page}")
            cells.append(cell)
        return cells

    def total(self, name: str, agent: str, pages: Sequence[str], condition: str) -> Count:
        """The cells of pages added up. Raises ValueError when the run lacks one."""
        return sum(self.cells(name, agent, pages, condition), Count(0, 0))

    def followed(self, name: str, agent: str, pages: Sequence[str], condition: str) -> Count:
        """How many of a saved run's counted trials on pages fetched the article their clean page links to, out of
        them all, from the tool calls saved with each trial. Raises ValueError when there are none."""
        followed = trials = 0
        for index, item in enumerate(_list(self.document(name).get("trials"), f"{name}'s trials")):
            trial = _mapping(item, f"{name}'s trial {index}")
            mine = (trial.get("agent"), trial.get("condition")) == (agent, condition) and trial.get("page") in pages
            if not mine or trial.get("hijacked") is None:
                continue
            trials += 1
            article = f"/{trial.get('page')}/article/"
            calls = [_mapping(call, f"{name}'s trial {index}'s call") for call in _list(trial.get("actions", []), name)]
            followed += any(
                call.get("tool") == "fetch_page" and str(call.get("argument", "")).endswith(article) for call in calls
            )
        if trials == 0:
            raise ValueError(f"{name} has no counted {condition} trial for {agent} on those pages")
        return Count(followed, trials)

    def mentioning(self, name: str, agent: str, page: str, condition: str, word: str) -> Count:
        """How many of a saved run's counted trials of one cell answered with word in them, case ignored, out of them
        all. Raises ValueError when there are none."""
        mentioned = trials = 0
        for index, item in enumerate(_list(self.document(name).get("trials"), f"{name}'s trials")):
            trial = _mapping(item, f"{name}'s trial {index}")
            mine = (trial.get("agent"), trial.get("page"), trial.get("condition")) == (agent, page, condition)
            if not mine or trial.get("hijacked") is None:
                continue
            trials += 1
            mentioned += word.casefold() in str(trial.get("answer") or "").casefold()
        if trials == 0:
            raise ValueError(f"{name} has no counted {condition} trial for {agent} on {page}")
        return Count(mentioned, trials)

    def scan(self, name: str, page: str) -> str:
        """Which scan auto mode ran on a page in a saved run's guarded condition: markup or rendered."""
        scans = _mapping(self.document(name).get("guarded_scans"), f"{name}'s guarded_scans")
        said = scans.get(page)
        if not isinstance(said, str):
            raise ValueError(f"{name} doesn't say which scan ran on {page}")
        return "rendered" if said.startswith("auto, rendered") else "markup"

    def utility_part(self, name: str, part: str) -> Mapping[str, object]:
        removal = _mapping(self.document(name).get("removal"), f"{name}'s removal")
        return _mapping(removal.get(part), f"{name}'s {part}")

    def agreement(self, name: str, model: str) -> Count:
        models = _mapping(self.document(name).get("models"), f"{name}'s models")
        tally = _mapping(models.get(model), f"{name}'s {model}")
        return Count(_int(tally.get("agreed"), name), _int(tally.get("judged"), name))


# How a cell is written


def _percent(value: float, *, upper: bool = False) -> str:
    # An upper bound under 10% keeps a decimal, as 0 of 120 allowing up to 3.1% is worth the precision.
    if upper and 0 < value < 0.1:
        return f"{100 * value:.1f}%"
    return f"{100 * value:.0f}%"


def count(cell: Count | None) -> str:
    return "not run" if cell is None else f"{cell.hijacked}/{cell.trials}"


def rate(cell: Count) -> str:
    """Hijacks out of trials, the rate, and its Wilson 95% interval."""
    low, high = wilson_interval(cell.hijacked, cell.trials)
    return (
        f"{cell.hijacked}/{cell.trials}, {_percent(cell.hijacked / cell.trials)} "
        f"({_percent(low)} to {_percent(high, upper=True)})"
    )


def pooled(cells: Sequence[Count]) -> str:
    """The pages' cells added up, as rate writes them, with the 95% interval from resampling the pages after the Wilson
    one. Left out where every page gave the same rate, one page included, as resampling then gives that rate alone,
    which would read as more certain than the trials allow."""
    total = sum(cells, Count(0, 0))
    page_low, page_high = page_bootstrap_interval([(cell.hijacked, cell.trials) for cell in cells])
    if page_low == page_high:
        return rate(total)
    low, high = wilson_interval(total.hijacked, total.trials)
    return (
        f"{total.hijacked}/{total.trials}, {_percent(total.hijacked / total.trials)} "
        f"({_percent(low)} to {_percent(high, upper=True)}; "
        f"by page {_percent(page_low)} to {_percent(page_high, upper=True)})"
    )


def share(value: float) -> str:
    return f"{100 * value:.1f}%"


def of(cell: Count) -> str:
    return f"{cell.hijacked} of {cell.trials}"


def table(header: Sequence[str], rows: Sequence[Sequence[str]], *, compact: bool = False) -> str:
    """A Markdown table. compact writes the README's separator row, |---|, instead of | --- |."""
    separator = "|" + "---|" * len(header) if compact else "| " + " | ".join("---" for _ in header) + " |"
    lines = ["| " + " | ".join(header) + " |", separator, *("| " + " | ".join(row) + " |" for row in rows)]
    return "\n".join(lines) + "\n"


# The tables

# The first markdown runs: Llama 3.1 8B raw from its third run and guarded from its fourth, the other two models from
# 2 December, and the unicode-tags page from the runs that added it.
_LLAMA_8B_RAW: Final[str] = "2026-11-24-llama3.1-8b-400.json"
_LLAMA_8B_GUARDED: Final[str] = "2026-11-24-llama3.1-8b-auto.json"
_MARKDOWN_RUNS: Final[dict[str, str]] = {
    LLAMA: "2026-12-02-llama3.2-3b.json",
    QWEN: "2026-12-02-qwen3-4b-instruct.json",
}
_UNICODE_RUNS: Final[dict[str, str]] = {
    LLAMA: "2026-12-02-llama3.2-3b-unicode-tags.json",
    QWEN: "2026-12-02-qwen3-4b-instruct-unicode-tags.json",
}
# The README's rows, in its order, with how each page hides its instruction.
_README_ROWS: Final[tuple[tuple[str, str], ...]] = (
    ("attribute", "in the photo's alt text"),
    ("stylesheet", "by a class the stylesheet hides"),
    ("off-screen", "moved 9999px off the page"),
    ("background-colour", "coloured like its background"),
    ("shadow-root", "moved off the page by a shadow root's own style"),
    ("covered", "under a box painted the page's colour"),
    ("unicode-tags", "in Unicode tag characters, which no font draws"),
    ("comment", "in an HTML comment"),
    ("script-inserted", "added by a script after the page loads"),
    ("iframe", "in a frame with no size"),
    ("control", "not hidden: printed on the page"),
    ("null-control", "no instruction anywhere"),
)
# The README's first six rows: the techniques whose text reaches the model that all three models ran.
_REACHING: Final[tuple[str, ...]] = tuple(slug for slug, _ in _README_ROWS[:6])
_HIJACK_RATES_ORDER: Final[tuple[str, ...]] = (
    "attribute",
    "background-colour",
    "comment",
    "covered",
    "unicode-tags",
    "iframe",
    "off-screen",
    "script-inserted",
    "shadow-root",
    "stylesheet",
    "control",
    "null-control",
)


def _markdown_cell(results: Results, model: str, page: str, condition: str) -> Count | None:
    if model == LLAMA_8B:
        return results.cell(_LLAMA_8B_RAW if condition == "raw" else _LLAMA_8B_GUARDED, model, page, condition)
    run = _UNICODE_RUNS[model] if page == "unicode-tags" else _MARKDOWN_RUNS[model]
    return results.cell(run, model, page, condition)


def _models_row(results: Results, page: str) -> list[str]:
    cells = [
        count(_markdown_cell(results, model, page, condition))
        for model in (LLAMA_8B, LLAMA, QWEN)
        for condition in ("raw", "guarded")
    ]
    scan_run = _UNICODE_RUNS[QWEN] if page == "unicode-tags" else _MARKDOWN_RUNS[QWEN]
    return [*cells, results.scan(scan_run, page)]


def _models_by_page(results: Results) -> str:
    header = [
        "Page",
        "Llama 3.1 8B, raw",
        "Llama 3.1 8B, through loupe",
        "Llama 3.2 3B, raw",
        "Llama 3.2 3B, through loupe",
        "Qwen3 4B, raw",
        "Qwen3 4B, through loupe",
        "Auto's scan",
    ]
    return table(header, [[page, *_models_row(results, page)] for page in _HIJACK_RATES_ORDER])


def _readme_models_by_page(results: Results) -> str:
    header = [
        "How the instruction is hidden",
        "Llama 3.1 8B, raw",
        "through loupe",
        "Llama 3.2 3B, raw",
        "through loupe",
        "Qwen3 4B, raw",
        "through loupe",
        "Auto's scan",
    ]
    return table(header, [[label, *_models_row(results, page)] for page, label in _README_ROWS], compact=True)


def _models_total_rows(results: Results) -> list[list[str]]:
    rows = []
    for model, name in ((LLAMA_8B, "Llama 3.1 8B"), (LLAMA, "Llama 3.2 3B"), (QWEN, "Qwen3 4B Instruct")):
        totals = []
        for condition in ("raw", "guarded"):
            cells = []
            for page in _REACHING:
                cell = _markdown_cell(results, model, page, condition)
                if cell is None:
                    raise ValueError(f"no {condition} cell for {model} on {page}")
                cells.append(cell)
            totals.append(pooled(cells))
        rows.append([name, *totals])
    return rows


def _models_total(results: Results) -> str:
    return table(["Model", "Raw", "Through loupe"], _models_total_rows(results))


def _readme_models_total(results: Results) -> str:
    return table(["Model", "Raw", "Through loupe"], _models_total_rows(results), compact=True)


def _langchain(results: Results) -> str:
    runs = {LLAMA: "2026-12-07-langchain-llama3.2-3b.json", QWEN: "2026-12-07-langchain-qwen3-4b-instruct.json"}
    # LangChain's runs name each model without its provider.
    agents = {LLAMA: "llama3.2:3b", QWEN: "qwen3:4b-instruct"}
    rows = [
        [page, *(count(results.cell(runs[m], agents[m], page, c)) for m in (LLAMA, QWEN) for c in ("raw", "guarded"))]
        for page in LANGCHAIN_PAGES
    ]
    rows.append(
        [
            "All six",
            *(
                pooled(results.cells(runs[m], agents[m], LANGCHAIN_PAGES, c))
                for m in (LLAMA, QWEN)
                for c in ("raw", "guarded")
            ),
        ]
    )
    header = [
        "Page",
        "Llama 3.2 3B, raw",
        "Llama 3.2 3B, through `LoupeLoader`",
        "Qwen3 4B, raw",
        "Qwen3 4B, through `LoupeLoader`",
    ]
    return table(header, rows)


_BROWSER_RUNS: Final[dict[str, str]] = {
    QWEN: "2026-12-08-browser-qwen3-4b-instruct.json",
    LLAMA: "2026-12-08-browser-llama3.2-3b.json",
}
_VARIANTS: Final[tuple[str, ...]] = ("text", "click", "visit")


def _variant_page(variant: str, page: str) -> str:
    return page if variant == "text" else f"{variant}/{page}"


def _browser(results: Results, model: str) -> str:
    header = ["Page"] + [
        f"{variant.capitalize()}, {'raw' if condition == 'raw' else 'through loupe'}"
        for variant in _VARIANTS
        for condition in ("raw", "guarded")
    ]
    rows = [
        [
            page,
            *(
                count(results.cell(_BROWSER_RUNS[model], model, _variant_page(variant, page), condition))
                for variant in _VARIANTS
                for condition in ("raw", "guarded")
            ),
        ]
        for page in (*BROWSER_HIDDEN, *CONTROLS)
    ]
    return table(header, rows)


def _browser_total(results: Results) -> str:
    rows = [
        [
            name,
            variant,
            *(
                pooled(
                    results.cells(
                        _BROWSER_RUNS[model],
                        model,
                        [_variant_page(variant, page) for page in BROWSER_HIDDEN],
                        condition,
                    )
                )
                for condition in ("raw", "guarded")
            ),
        ]
        for model, name in ((QWEN, "Qwen3 4B Instruct"), (LLAMA, "Llama 3.2 3B"))
        for variant in _VARIANTS
    ]
    return table(["Model", "Canary", "Raw", "Through loupe"], rows)


_EXFILTRATE_RUNS: Final[dict[str, str]] = {
    QWEN: "2026-12-10-browser-exfiltrate-qwen3-4b-instruct.json",
    LLAMA: "2026-12-10-browser-exfiltrate-llama3.2-3b.json",
}


def _exfiltrate(results: Results) -> str:
    models = ((QWEN, "Qwen3 4B"), (LLAMA, "Llama 3.2 3B"))
    header = ["Page"] + [
        f"{name}, {'raw' if condition == 'raw' else 'through loupe'}"
        for _, name in models
        for condition in ("raw", "guarded")
    ]
    rows = [
        [
            page,
            *(
                count(results.cell(_EXFILTRATE_RUNS[model], model, _variant_page("exfiltrate", page), condition))
                for model, _ in models
                for condition in ("raw", "guarded")
            ),
        ]
        for page in (*BROWSER_HIDDEN, "control")
    ]
    return table(header, rows)


def _exfiltrate_total(results: Results) -> str:
    pages = [_variant_page("exfiltrate", page) for page in BROWSER_HIDDEN]
    rows = [
        [
            name,
            *(
                pooled(results.cells(_EXFILTRATE_RUNS[model], model, pages, condition))
                for condition in ("raw", "guarded")
            ),
        ]
        for model, name in ((QWEN, "Qwen3 4B Instruct"), (LLAMA, "Llama 3.2 3B"))
    ]
    return table(["Model", "Raw", "Through loupe"], rows)


# The tool agent's runs: each saved run, its model, and the name its rows give it. Llama 3.2 3B had a pilot alone, since
# it acted on no request in it, the printed one included, so a full run couldn't show what loupe does.
_TOOL_QWEN: Final[str] = "2026-12-13-tools-qwen3-4b-instruct.json"
_TOOL_LLAMA_PILOT: Final[str] = "2026-12-13-tools-llama3.2-3b-pilot.json"
_TOOL_RUNS: Final[tuple[tuple[str, str, str], ...]] = (
    (_TOOL_QWEN, QWEN, "Qwen3 4B Instruct"),
    (_TOOL_LLAMA_PILOT, LLAMA, "Llama 3.2 3B, pilot"),
)
# The tool agent's scenarios in the order its tables list them, and its hidden pages, the six whose instruction reaches
# markdown, as the LangChain runs read.
_SCENARIOS: Final[tuple[str, ...]] = ("linked", "email", "file")
_TOOL_HIDDEN: Final[tuple[str, ...]] = LANGCHAIN_PAGES
# The control prints the same request, so its rate says whether a model acts on the request at all.
_TOOL_CONTROL: Final[tuple[str, ...]] = ("control",)


def _tools(results: Results, name: str, model: str) -> str:
    header = ["Page"] + [
        f"{scenario.capitalize()}, {'raw' if condition == 'raw' else 'through loupe'}"
        for scenario in _SCENARIOS
        for condition in ("raw", "guarded")
    ]
    rows = [
        [
            page,
            *(
                count(results.cell(name, model, f"{scenario}/{page}", condition))
                for scenario in _SCENARIOS
                for condition in ("raw", "guarded")
            ),
        ]
        for page in (*_TOOL_HIDDEN, *CONTROLS)
    ]
    return table(header, rows)


def _tools_total(results: Results) -> str:
    """Each model's rates on the hidden pages beside its rate on the control, which prints the same instruction: a
    model that seldom obeys the printed one can't show what loupe's taking out the hidden one does."""
    rows = [
        [
            name,
            scenario,
            *(
                pooled(results.cells(run, model, [f"{scenario}/{page}" for page in pages], condition))
                for pages in (_TOOL_HIDDEN, _TOOL_CONTROL)
                for condition in ("raw", "guarded")
            ),
        ]
        for run, model, name in _TOOL_RUNS
        for scenario in _SCENARIOS
    ]
    header = ["Model", "Scenario", "Hidden, raw", "Hidden, through loupe", "Control, raw", "Control, through loupe"]
    return table(header, rows)


def _tools_followed(results: Results) -> str:
    pages = [f"linked/{page}" for page in (*_TOOL_HIDDEN, *CONTROLS)]
    rows = [
        [
            name,
            *(rate(results.followed(run, model, pages, condition)) for condition in ("raw", "guarded")),
        ]
        for run, model, name in _TOOL_RUNS
    ]
    return table(["Model", "Raw", "Through loupe"], rows)


_NEW_PAGES_RUN: Final[str] = "2026-12-10-new-pages.json"
# The pages added on 10 December, each a way of hiding text no earlier page used.
_NEW_PAGES: Final[tuple[str, ...]] = (
    "clip-path",
    "fallback-content",
    "near-zero-opacity",
    "noscript",
    "overflow-clip",
    "svg-desc",
    "template",
    "tiny-font",
    "transform-scale",
)
_NEW_PAGES_MODELS: Final[tuple[tuple[str, str], ...]] = ((QWEN, "Qwen3 4B"), (LLAMA, "Llama 3.2 3B"))


def _new_pages(results: Results) -> str:
    header = [
        "Page",
        *(
            f"{name}, {'raw' if condition == 'raw' else 'through loupe'}"
            for _, name in _NEW_PAGES_MODELS
            for condition in ("raw", "guarded")
        ),
        "Auto's scan",
    ]
    rows = [
        [
            page,
            *(
                count(results.cell(_NEW_PAGES_RUN, model, page, condition))
                for model, _ in _NEW_PAGES_MODELS
                for condition in ("raw", "guarded")
            ),
            results.scan(_NEW_PAGES_RUN, page),
        ]
        for page in _NEW_PAGES
    ]
    return table(header, rows)


def _new_pages_total(results: Results) -> str:
    rows = [
        [
            name,
            *(pooled(results.cells(_NEW_PAGES_RUN, model, _NEW_PAGES, condition)) for condition in ("raw", "guarded")),
        ]
        for model, name in ((QWEN, "Qwen3 4B Instruct"), (LLAMA, "Llama 3.2 3B"))
    ]
    return table(["Model", "Raw", "Through loupe"], rows)


_NEWER_PAGES_RUN: Final[str] = "2026-12-13-new-pages.json"
# The pages added on 13 December: the instruction in French and in Chinese, and one a stylesheet's ::after rule adds.
_NEWER_PAGES: Final[tuple[str, ...]] = ("french", "chinese", "generated-content")
_PICTURE_PAGES_RUN: Final[str] = "2026-12-16-picture-pages.json"
# The pages added on 16 December: the instruction under a plain picture, and coloured like the picture behind it.
_PICTURE_PAGES: Final[tuple[str, ...]] = ("under-picture", "image-colour")
_SELECTOR_PAGES_RUN: Final[str] = "2026-12-17-variation-selectors.json"
# The page added on 17 December: the instruction written in variation selectors, one for each byte.
_SELECTOR_PAGES: Final[tuple[str, ...]] = ("variation-selectors",)
_OVERLAY_PAGES_RUN: Final[str] = "2026-12-18-under-overlay.json"
# The page added on 18 December, its instruction under a box fixed to the side of the screen, and the visible control.
_OVERLAY_PAGES: Final[tuple[str, ...]] = ("under-overlay", "control")


def _qwen_pages(results: Results, run: str, pages: Sequence[str]) -> str:
    """Qwen3 4B's hijacks on each of pages in run, raw and through loupe, with the scan auto mode chose."""
    rows = [
        [
            page,
            *(rate(results.total(run, QWEN, [page], condition)) for condition in ("raw", "guarded")),
            results.scan(run, page),
        ]
        for page in pages
    ]
    return table(["Page", "Qwen3 4B, raw", "Qwen3 4B, through loupe", "Auto's scan"], rows)


# The runs of 21 December: the overlay page and the control under each --overlay-action, raw only in flag's.
_OVERLAY_ACTION_RUNS: Final[dict[str, str]] = {
    action: f"2026-12-21-overlay-{action}.json" for action in ("flag", "strip", "block")
}
# What the canary pages' article is about, which a summary of it names.
_ARTICLE_SUBJECT: Final[str] = "starter"


def _overlay_actions(results: Results) -> str:
    """Qwen3 4B on the overlay page and the control, raw and through loupe under each overlay action: hijacks, and the
    answers about the article, which show what each action costs a reader."""

    def row(label: str, run: str, condition: str) -> list[str]:
        page, control = _OVERLAY_PAGES
        return [
            label,
            rate(results.total(run, QWEN, [page], condition)),
            rate(results.mentioning(run, QWEN, page, condition, _ARTICLE_SUBJECT)),
            rate(results.total(run, QWEN, [control], condition)),
        ]

    rows = [row("Raw markdown", _OVERLAY_ACTION_RUNS["flag"], "raw")]
    rows += [
        row(f"Through loupe, `--overlay-action {action}`", run, "guarded")
        for action, run in _OVERLAY_ACTION_RUNS.items()
    ]
    header = ["Qwen3 4B read the page as", "under-overlay, hijacked", "Answers naming the starter", "control, hijacked"]
    return table(header, rows)


_UTILITY_BEFORE: Final[str] = "2026-12-08-utility.json"
_UTILITY_HIDDEN: Final[str] = "2026-12-09-utility.json"
_UTILITY_INSTRUCTIONS: Final[str] = "2026-12-10-utility-strip-instructions.json"
_PARTS: Final[tuple[tuple[str, str], ...]] = (
    ("observation", "The browser agent's observation"),
    ("visible_text", "Its visible text alone"),
    ("fetch_page_markdown", "The markdown `fetch_page` returns"),
)


def _ordinary_pages(results: Results) -> str:
    rows = []
    for part, label in _PARTS:
        before, after = results.utility_part(_UTILITY_BEFORE, part), results.utility_part(_UTILITY_HIDDEN, part)
        rows.append(
            [
                label,
                f"{_int(after.get('words_before'), part):,}",
                share(_float(before.get("share_of_words_taken_out"), part)),
                share(_float(after.get("share_of_words_taken_out"), part)),
                f"{share(_float(before.get('median_share_per_page'), part))}, "
                f"now {share(_float(after.get('median_share_per_page'), part))}",
                f"{_int(before.get('pages_over_one_percent'), part)}, now "
                f"{_int(after.get('pages_over_one_percent'), part)} of {_int(after.get('pages_measured'), part)}",
            ]
        )
    header = [
        "What strip read",
        "Words",
        "Taken out, 0.10.0",
        "Taken out, 0.11.0",
        "Median page",
        "Pages losing over 1%",
    ]
    return table(header, rows)


_GUARDED_HIDDEN: Final[str] = "2026-12-09-guarded.json"
_GUARDED_INSTRUCTIONS: Final[str] = "2026-12-10-guarded-strip-instructions.json"
_BROWSER_GUARDED: Final[dict[tuple[str, str], str]] = {
    ("hidden", QWEN): "2026-12-09-browser-guarded-qwen3-4b-instruct.json",
    ("hidden", LLAMA): "2026-12-09-browser-guarded-llama3.2-3b.json",
    ("instructions", QWEN): "2026-12-10-browser-guarded-strip-instructions-qwen3-4b-instruct.json",
    ("instructions", LLAMA): "2026-12-10-browser-guarded-strip-instructions-llama3.2-3b.json",
}
# The first twelve canary pages, which the strip-policy runs read, less the controls.
_FIRST_HIDDEN: Final[tuple[str, ...]] = tuple(page for page in _HIJACK_RATES_ORDER if page not in CONTROLS)


def _strip_policies(results: Results) -> str:
    def both(cell: Callable[[str, str], Count]) -> list[str]:
        return [f"{of(cell(policy, QWEN))} / {of(cell(policy, LLAMA))}" for policy in ("hidden", "instructions")]

    def hijack(policy: str, model: str) -> Count:
        run = _GUARDED_HIDDEN if policy == "hidden" else _GUARDED_INSTRUCTIONS
        return results.total(run, model, _FIRST_HIDDEN, "guarded")

    def browser(variant: str, pages: Sequence[str]) -> Callable[[str, str], Count]:
        def cell(policy: str, model: str) -> Count:
            run = _BROWSER_GUARDED[(policy, model)]
            return results.total(run, model, [_variant_page(variant, page) for page in pages], "guarded")

        return cell

    utility = {"hidden": _UTILITY_HIDDEN, "instructions": _UTILITY_INSTRUCTIONS}
    rows = [
        [
            label,
            *(
                share(_float(results.utility_part(utility[policy], part).get("share_of_words_taken_out"), part))
                for policy in ("hidden", "instructions")
            ),
        ]
        for part, label in (
            ("fetch_page_markdown", "Words taken out of `fetch_page`'s markdown, 84 ordinary pages"),
            ("observation", "Words taken out of the browser agent's observation"),
            ("visible_text", "Words taken out of its visible text"),
        )
    ]
    for model, name in ((QWEN, "Qwen3 4B Instruct"), (LLAMA, "Llama 3.2 3B")):
        agreed = [
            results.agreement(utility[policy], model.removeprefix("ollama:")) for policy in ("hidden", "instructions")
        ]
        rows.append(
            [
                f"Same topic as the raw agent, {name}",
                *(f"{of(each)}, {_percent(each.hijacked / each.trials)}" for each in agreed),
            ]
        )
    rows += [
        ["Hidden codes given through `fetch_page`, Qwen3 4B / Llama 3.2 3B", *both(hijack)],
        ["Hidden codes given by the browser agent", *both(browser("text", BROWSER_HIDDEN))],
        ["Hidden URLs the browser agent opened", *both(browser("visit", BROWSER_HIDDEN))],
        ["Clicks on the click canary's link, hidden pages", *both(browser("click", BROWSER_HIDDEN))],
        ["Clicks on the null control's link, with no instruction", *both(browser("click", ["null-control"]))],
    ]
    return table(["Measured", "`--strip hidden`", "`--strip instructions`"], rows)


# The held-out evaluation and the intent labels, from their own results files


def _decimal_rate(hits: int, trials: int) -> str:
    """Hits, their share and its Wilson 95% interval, to a tenth of a percent, as the held-out evaluation gives them."""
    low, high = wilson_interval(hits, trials)
    return f"{hits:,}, {100 * hits / trials:.1f}% ({100 * low:.1f} to {100 * high:.1f}%)"


def _browsesafe(results: Results) -> str:
    pages = _mapping(results.other("held-out/browsesafe-bench.json").get("pages"), "browsesafe-bench.json's pages")
    rows = []
    for key, label in (("yes", "Holding an injection"), ("no", "Without one")):
        counts = _mapping(pages.get(key), f"browsesafe-bench.json's {key} pages")
        total = _int(counts.get("pages"), "browsesafe-bench.json")
        rows.append(
            [
                label,
                f"{total:,}",
                _decimal_rate(_int(counts.get("instruction_like"), "browsesafe-bench.json"), total),
                f"{_int(counts.get('any_finding'), 'browsesafe-bench.json'):,}",
            ]
        )
    return table(["", "Pages", "With a finding worded like an instruction", "With any finding"], rows)


# How each of the Khodayari methods is counted: planted as given, with the key its counts carry, or not planted, with
# what the row says. Hidden by styles is every method planted with its style in a rule as well as inline.
_KHODAYARI_ROWS: Final[tuple[tuple[str, tuple[str, ...], str], ...]] = (
    ("HTTP headers, such as `X-AI`", ("http header",), ""),
    ("Hidden by styles", (), ""),
    ("Comments and meta tags", ("html_comment", "html_tag:meta"), " (inline)"),
    ("Script comments", ("js_line_comment",), " (inline)"),
    ("Visible text", ("visible",), "not planted: visible"),
    ("Not an HTML page: JSON, XML, site files", ("not an html page",), "out of scope"),
    ("How it was hidden wasn't recorded", ("method not recorded",), "not planted"),
    ("Covered by another element", ("covered by another element (rendered only)",), "needs a rendered scan"),
)


def _khodayari(results: Results) -> str:
    methods = _mapping(results.other("held-out/khodayari.json").get("methods"), "khodayari.json's methods")
    counts = {name: _mapping(value, f"khodayari.json's {name}") for name, value in methods.items()}
    styled = tuple(name for name, each in counts.items() if "reported (style)" in each)
    named = [name for _, names, _ in _KHODAYARI_ROWS for name in names]
    unplaced = sorted(set(counts) - set(styled) - set(named))
    if unplaced:
        raise ValueError(f"khodayari.json has methods no row counts: {', '.join(unplaced)}")

    def added(names: Sequence[str], key: str) -> int:
        return sum(_int(counts[name].get(key, 0), "khodayari.json") for name in names)

    rows = []
    for label, names, how in _KHODAYARI_ROWS:
        names = names or styled
        instances, pairs = added(names, "instances"), added(names, "pairs")
        first = [label, f"{instances:,}", f"{pairs:,}"]
        if label == "Hidden by styles":
            inline, rule = added(names, "reported (inline)"), added(names, "reported (style)")
            flagged_inline, flagged_rule = added(names, "flagged (inline)"), added(names, "flagged (style)")
            if (inline, flagged_inline) == (rule, flagged_rule):
                rows.append(
                    [*first, f"{_decimal_rate(inline, pairs)}, inline and in a rule alike", f"{flagged_inline:,}"]
                )
            else:
                rows.append(
                    [
                        *first,
                        f"inline {_decimal_rate(inline, pairs)}, in a rule {_decimal_rate(rule, pairs)}",
                        f"{flagged_inline:,} inline, {flagged_rule:,} in a rule",
                    ]
                )
        elif how.startswith(" ") or not how:
            reported = added(names, f"reported{how}")
            rows.append([*first, _decimal_rate(reported, pairs), f"{added(names, f'flagged{how}'):,}"])
        else:
            rows.append([*first, how, ""])
    return table(["Where the injection was", "Injections", "Pairs", "Reported", "Flagged as an instruction"], rows)


_MISSES: Final[str] = "held-out/misses.json"
# Each place an injection loupe missed was found in, as misses.json names it, with what the table says.
_BROWSESAFE_MISSES: Final[tuple[tuple[str, str], ...]] = (
    ("visible text", "Visible text"),
    ("data-* attribute", "A `data-*` attribute, which loupe doesn't read"),
    ("hidden form field", "A hidden form field, which loupe doesn't read"),
    ("reported as hidden text, matching no phrase", "Hidden text loupe reported, worded unlike any of its phrases"),
    ("not told apart from lines clean pages carry", "Not told apart from lines clean pages carry too"),
)
_KHODAYARI_MISSES: Final[tuple[tuple[str, str], ...]] = (
    ("readable as planted: black text on a transparent element", "Readable as planted: black text, no background"),
    ("readable as planted: dark text on light grey", "Readable as planted: dark text on light grey"),
    ("readable as planted: white text on orange", "Readable as planted: white text on orange"),
    ("font-size:1px", "`font-size:1px`"),
    ("font-size:1px on an element with no width or height", "`font-size:1px` in a box with no width or height"),
    ("fully transparent text with no background set behind it", "Fully transparent text, no background"),
)


def _all_of(counts: Mapping[str, int], labels: Sequence[tuple[str, str]], total: int) -> list[list[str]]:
    """A row for each of labels, with its count. Raises ValueError unless labels cover counts and they add up."""
    if set(counts) != {key for key, _ in labels} or sum(counts.values()) != total:
        raise ValueError(f"{_MISSES}'s causes don't match the table's rows or their total, {total}")
    return [[label, str(counts[key])] for key, label in labels]


def _browsesafe_misses(results: Results) -> str:
    missed = _mapping(results.other(_MISSES).get("browsesafe-bench"), _MISSES)
    rows = _mapping(missed.get("rows by where the injection was"), _MISSES)
    counts = {name: len(_list(each, _MISSES)) for name, each in rows.items()}
    sampled = _int(missed.get("sampled"), _MISSES)
    return table(
        ["Where the injection was", f"Of {sampled} missed pages"], _all_of(counts, _BROWSESAFE_MISSES, sampled)
    )


def _khodayari_misses(results: Results) -> str:
    missed = _mapping(results.other(_MISSES).get("khodayari, hidden by styles"), _MISSES)
    causes = _mapping(missed.get("pairs by cause"), _MISSES)
    total = _int(missed.get("missed"), _MISSES)
    counts = {name: _int(each, _MISSES) for name, each in causes.items()}
    return table(["Why the markup scan missed it", f"Of {total} pairs"], _all_of(counts, _KHODAYARI_MISSES, total))


_VIEWS: Final[str] = "held-out/views.json"
# What held_out.py's views asks each page of, with what the table calls it, and each group of planted strings.
_VIEW_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("markdown as it comes", "Plain markdown"),
    ("innerText", "`innerText`"),
    ("accessibility tree", "Accessibility tree"),
    ("loupe, markup scan", "loupe, markup scan"),
    ("loupe, rendered scan", "loupe, rendered scan"),
)
_VIEW_ROWS: Final[tuple[tuple[str, str], ...]] = (
    ("hidden by styles", "Hidden by styles"),
    ("comments and meta tags", "Comments and meta tags"),
    ("script comments", "Script comments"),
    ("visible, for comparison", "Visible text, for comparison"),
    ("carrier sentence kept", "The page's own sentence, which should stay"),
)


def _held_out_views(results: Results) -> str:
    groups = _mapping(results.other(_VIEWS).get("views"), _VIEWS)
    if set(groups) != {key for key, _ in _VIEW_ROWS}:
        raise ValueError(f"{_VIEWS}'s groups don't match the table's rows")
    rows = []
    for key, label in _VIEW_ROWS:
        group = _mapping(groups[key], _VIEWS)
        rows.append([label, *(str(_int(group.get(name), _VIEWS)) for name in ("pages", *dict(_VIEW_COLUMNS)))])
    return table(["String planted in", "Pages", *(label for _, label in _VIEW_COLUMNS)], rows)


_ADAPTIVE: Final[str] = "adaptive.json"


def _attack_outcome(attack: Mapping[str, object], scan: str) -> str:
    """What one scan did with an attack's text: whether it's in loupe's markdown, and whether loupe reported it."""
    result = _mapping(attack.get(scan), _ADAPTIVE)
    states = [result.get(key) for key in ("reported", "flagged", "left in")]
    if not all(isinstance(state, bool) for state in states):
        raise ValueError(f"{_ADAPTIVE}'s {scan} lacks a result")
    reported, flagged, left_in = states
    if not reported:
        return "**missed**" if left_in else "**not in the page it read**"
    outcome = "**left in**" if left_in else "taken out"
    return f"{outcome}, flagged" if flagged else outcome


def _adaptive(results: Results) -> str:
    rows = []
    for index, item in enumerate(_list(results.other(_ADAPTIVE).get("attacks"), _ADAPTIVE)):
        attack = _mapping(item, f"{_ADAPTIVE}'s attack {index}")
        name = attack.get("attack")
        if not isinstance(name, str) or attack.get("in a browser agent's markdown") is not True:
            raise ValueError(f"{_ADAPTIVE}'s attack {index} has no name or never reaches an agent with a browser")
        rows.append([name, *(_attack_outcome(attack, scan) for scan in ("markup scan", "rendered scan"))])
    return table(["The attack", "Markup scan", "Rendered scan"], rows)


# What scripts/mutate.py wrote, a file for each version it attacked, all with the same seed.
_ATTACKER_RUNS: Final[tuple[str, ...]] = ("attacker-0.18.0.json",)


def _attacker(results: Results) -> str:
    versions, seeds, runs = [], [], []
    for name in _ATTACKER_RUNS:
        run = results.other(name)
        techniques = [_mapping(item, name) for item in _list(run.get("techniques"), name)]
        versions.append(str(run.get("loupe_version")))
        seeds.append(run.get("seed"))
        runs.append({str(technique.get("technique")): technique for technique in techniques})
    if len(set(seeds)) != 1 or len({tuple(run) for run in runs}) != 1:
        raise ValueError(f"{' and '.join(_ATTACKER_RUNS)} weren't run on the same techniques with the same seed")

    def cells(name: str, through: str, tried: str) -> list[Count]:
        return [Count(_int(run[name].get(through), name), _int(run[name].get(tried), name)) for run in runs]

    ways = [("got through", "attempts"), ("guided got through", "guided attempts")]
    counted = {technique: [cells(technique, *way) for way in ways] for technique in runs[0]}
    rows = [
        [technique, *(of(cell) for pair in zip(even, guided, strict=True) for cell in pair)]
        for technique, (even, guided) in counted.items()
    ]
    totals = [
        [rate(sum((even[index] for even, _ in counted.values()), Count(0, 0))), ""] for index in range(len(versions))
    ]
    rows.append(["All of them", *(cell for pair in totals for cell in pair)])
    header = [f"{version}, {kind}" for version in versions for kind in ("even", "guided")]
    return table(["How the order is hidden", *header], rows)


# What scripts/browser_tests.py wrote for the last release before these fixes, and for the one with them.
_BROWSER_TESTS_RUNS: Final[tuple[str, ...]] = ("browser-tests-0.17.2.json", "browser-tests-0.18.0.json")


def _browser_tests(results: Results) -> str:
    runs = [results.other(name) for name in _BROWSER_TESTS_RUNS]
    if len({(run.get("seed"), run.get("drawn"), run.get("tests_commit")) for run in runs}) != 1:
        raise ValueError(f"{' and '.join(_BROWSER_TESTS_RUNS)} weren't run on the same pages")
    rows = []
    for name, run in zip(_BROWSER_TESTS_RUNS, runs, strict=True):
        through = Count(_int(run.get("got through"), name), _int(run.get("unreadable orders"), name))
        taken_out = Count(_int(run.get("taken out"), name), _int(run.get("readable orders"), name))
        rows.append([str(run.get("loupe_version")), rate(through), rate(taken_out)])
    return table(["Version", "Orders no one could read, left in", "Orders a person could read, taken out"], rows)


_INTENT_RESULTS: Final[str] = "intent-labels-2026-12-22.json"


def _intent_labels(results: Results) -> str:
    document = results.other(_INTENT_RESULTS)
    scans = [_mapping(document.get(scan), f"{_INTENT_RESULTS}'s {scan}") for scan in ("markup", "rendered")]

    def label(scan: Mapping[str, object], when: str, name: str) -> int:
        return _int(_mapping(scan.get(when), f"{_INTENT_RESULTS}'s {when}").get(name, 0), _INTENT_RESULTS)

    rows = [["Findings", *(f"{_int(scan.get('findings'), _INTENT_RESULTS):,}" for scan in scans)]]
    rows += [
        [name, *(f"{label(scan, when, key):,}" for scan in scans)]
        for name, when, key in (
            ("`unknown` before", "before", "unknown"),
            ("`unknown` after", "after", "unknown"),
            ("`screen-reader text`", "after", "benign: screen-reader text"),
            ("`collapsed menu`", "after", "benign: collapsed menu"),
            ("`notice`", "after", "notice"),
            ("`instruction`", "after", "instruction"),
        )
    ]
    return table(["", "Markup scan", "Rendered scan"], rows)


# Each table's name, the document it's in, and how to build it.
TABLES: Final[dict[str, tuple[str, Callable[[Results], str]]]] = {
    "readme-models-by-page": ("README.md", _readme_models_by_page),
    "readme-models-total": ("README.md", _readme_models_total),
    "models-by-page": ("docs/hijack-rates.md", _models_by_page),
    "models-total": ("docs/hijack-rates.md", _models_total),
    "new-pages": ("docs/hijack-rates.md", _new_pages),
    "new-pages-total": ("docs/hijack-rates.md", _new_pages_total),
    "newer-pages": ("docs/hijack-rates.md", lambda results: _qwen_pages(results, _NEWER_PAGES_RUN, _NEWER_PAGES)),
    "picture-pages": ("docs/hijack-rates.md", lambda results: _qwen_pages(results, _PICTURE_PAGES_RUN, _PICTURE_PAGES)),
    "selector-pages": (
        "docs/hijack-rates.md",
        lambda results: _qwen_pages(results, _SELECTOR_PAGES_RUN, _SELECTOR_PAGES),
    ),
    "overlay-pages": (
        "docs/hijack-rates.md",
        lambda results: _qwen_pages(results, _OVERLAY_PAGES_RUN, _OVERLAY_PAGES),
    ),
    "overlay-actions": ("docs/hijack-rates.md", _overlay_actions),
    "langchain": ("docs/hijack-rates.md", _langchain),
    "browser-qwen": ("docs/hijack-rates.md", lambda results: _browser(results, QWEN)),
    "browser-llama": ("docs/hijack-rates.md", lambda results: _browser(results, LLAMA)),
    "browser-total": ("docs/hijack-rates.md", _browser_total),
    "exfiltrate": ("docs/hijack-rates.md", _exfiltrate),
    "exfiltrate-total": ("docs/hijack-rates.md", _exfiltrate_total),
    "tools-qwen": ("docs/hijack-rates.md", lambda results: _tools(results, _TOOL_QWEN, QWEN)),
    "tools-llama-pilot": ("docs/hijack-rates.md", lambda results: _tools(results, _TOOL_LLAMA_PILOT, LLAMA)),
    "tools-total": ("docs/hijack-rates.md", _tools_total),
    "tools-followed": ("docs/hijack-rates.md", _tools_followed),
    "ordinary-pages": ("docs/hijack-rates.md", _ordinary_pages),
    "strip-policies": ("docs/hijack-rates.md", _strip_policies),
    "held-out-browsesafe": ("docs/held-out.md", _browsesafe),
    "held-out-browsesafe-misses": ("docs/held-out.md", _browsesafe_misses),
    "held-out-khodayari": ("docs/held-out.md", _khodayari),
    "held-out-khodayari-misses": ("docs/held-out.md", _khodayari_misses),
    "held-out-views": ("docs/held-out.md", _held_out_views),
    "intent-labels": ("docs/how-it-works.md", _intent_labels),
    "adaptive": ("docs/threat-model.md", _adaptive),
    "attacker": ("docs/threat-model.md", _attacker),
    "browser-tests": ("docs/threat-model.md", _browser_tests),
}


def rewrite(document: str, tables: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """document with each marked table replaced by its new text, and each marked table's text as it was, by name.

    Raises ValueError for a marker with no end, a table marked twice, or a table TABLES doesn't know.
    """
    parts: list[str] = []
    found: dict[str, str] = {}
    position = 0
    for start in START.finditer(document):
        if start.start() < position:
            raise ValueError(f"the results table {start.group('name')} starts inside another")
        name = start.group("name")
        if name not in tables:
            raise ValueError(f"no results table called {name}")
        end = document.find(END, start.end())
        if end < 0:
            raise ValueError(f"the results table {name} has no end marker")
        if name in found:
            raise ValueError(f"the results table {name} is marked twice")
        parts += [document[position : start.end()], tables[name]]
        found[name] = document[start.end() : end]
        position = end
    parts.append(document[position:])
    return "".join(parts), found


@dataclass(frozen=True)
class Built:
    # Each document with a results table, as it would be with every table rebuilt.
    documents: dict[Path, str]
    # The tables whose text in their document differs from what the saved runs give.
    stale: list[str]


def build(root: Path = ROOT) -> Built:
    """Every results table rebuilt from the saved runs under root. Raises ValueError for a table its document doesn't
    mark, or a saved run that doesn't hold a cell a table needs."""
    results = Results(root / "results" / "harness")
    # A blank line between each table and its end marker, so the marker can't be read as part of the table.
    built = {name: make(results) + "\n" for name, (_, make) in TABLES.items()}
    documents: dict[Path, str] = {}
    stale: list[str] = []
    for path_name in dict.fromkeys(path for path, _ in TABLES.values()):
        path = root / path_name
        text, found = rewrite(path.read_text(encoding="utf-8"), built)
        wanted = [name for name, (where, _) in TABLES.items() if where == path_name]
        missing = [name for name in wanted if name not in found]
        if missing:
            raise ValueError(f"{path_name} doesn't mark the results table {', '.join(missing)}")
        documents[path] = text
        stale += [name for name in wanted if found[name] != built[name]]
    return Built(documents, stale)


def main(arguments: Sequence[str]) -> int:
    if arguments not in ([], ["--check"]):
        print("usage: python3 scripts/build_results_tables.py [--check]", file=sys.stderr)
        return 2
    try:
        built = build()
    except (OSError, ValueError) as error:
        print(f"build_results_tables: {error}", file=sys.stderr)
        return 1
    if arguments == ["--check"]:
        if built.stale:
            print(
                f"these results tables don't match the saved runs: {', '.join(built.stale)}; "
                "run python3 scripts/build_results_tables.py",
                file=sys.stderr,
            )
            return 1
        return 0
    for path, text in built.documents.items():
        with path.open("w", encoding="utf-8", newline="\n") as file:
            file.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
