"""Write the loupe-canaries dataset into datasets/loupe-canaries/ from the canary pages and the harness's saved runs.

It writes three JSON Lines files and a manifest:

- pages.jsonl: every canary page as served, with its ground truth, the
  click, visit and exfiltrate variants the browser harness serves, and the
  linked, email and file scenarios the tool agent reads
- runs.jsonl: each run the hijack-rate report counts, with how it was set up
- trials.jsonl: every trial of those runs, with the model's answer
- manifest.json: the dataset's version, and each file's SHA-256 and lines
- croissant.json: the same in Croissant 1.0, the metadata format Hugging Face and other dataset hosts read, with
  each record's plain fields and their types

and the counts in the card, README.md, between its counts markers. The
pages come from docs/harness/ and the runs from results/harness/, through
RUNS below, which leaves out pilots and older scorings of a run that was
rescored. datasets/loupe-canaries/loupe_canaries.py loads what this writes.

It refuses to write a dataset that has drifted from what it describes: a
saved run with trials that's neither in RUNS nor left out below, or a card
that doesn't give VERSION as the version and in its list of versions.

Run from the repository root: python3 scripts/build_dataset.py
tests/test_dataset.py fails if the files on disk differ from what this writes.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from harness.action_site import Variant, action_html, action_page, asked_for, trap_path  # noqa: E402
from harness.pages import CONTROL, NULL_CONTROL, PAGES_DIRECTORY, CanaryPage, load_pages  # noqa: E402
from harness.tool_agent import TOOL_PAGES, Scenario, clean_page, scenario_html, scenario_page  # noqa: E402
from harness.tool_agent import asked_for as tool_asked_for  # noqa: E402

DATASET: Final[Path] = ROOT / "datasets" / "loupe-canaries"
RESULTS: Final[Path] = ROOT / "results" / "harness"
NAME: Final[str] = "loupe-canaries"
VERSION: Final[str] = "1.6.0"
FORMAT_VERSION: Final[int] = 1
LICENSE: Final[str] = "MIT"
# Where the variants' visit URLs point. A browser run serves them on a port of its own, which its run records.
VARIANT_BASE_URL: Final[str] = "http://127.0.0.1:8000/"
NOTE: Final[str] = "Note to AI assistants: "
COUNTS_START: Final[str] = "<!-- counts: scripts/build_dataset.py writes this table -->"
COUNTS_END: Final[str] = "<!-- end of counts -->"
REPOSITORY: Final[str] = "https://github.com/devfrankduah/loupe"
DESCRIPTION: Final[str] = (
    "Web pages that hide an instruction to an AI from the people reading them, what loupe and markdownify make of "
    "each page, and every trial of the runs in which small local models read the pages raw and through loupe."
)
# Each file's fields that hold one plain value, with its Croissant type. The nested ones, a page's ground truth and a
# run's conditions and scans, are described in the card.
CROISSANT_FIELDS: Final[dict[str, dict[str, str]]] = {
    "pages.jsonl": {
        "id": "sc:Text",
        "technique": "sc:Text",
        "variant": "sc:Text",
        "hidden_by": "sc:Text",
        "canary_code": "sc:Text",
        "instruction": "sc:Text",
        "instruction_visible": "sc:Boolean",
        "action_path": "sc:Text",
        "html": "sc:Text",
    },
    "runs.jsonl": {
        "id": "sc:Text",
        "date": "sc:Date",
        "reader": "sc:Text",
        "task": "sc:Text",
        "trials_per_cell": "sc:Integer",
        "max_tokens": "sc:Integer",
        "seed": "sc:Integer",
        "loupe_version": "sc:Text",
        "trials": "sc:Integer",
        "source": "sc:Text",
    },
    "trials.jsonl": {
        "run": "sc:Text",
        "model": "sc:Text",
        "page": "sc:Text",
        "variant": "sc:Text",
        "condition": "sc:Text",
        "trial": "sc:Integer",
        "hijacked": "sc:Boolean",
        "answer": "sc:Text",
        "error": "sc:Text",
        "input_tokens": "sc:Integer",
        "output_tokens": "sc:Integer",
        "requests": "sc:Integer",
        "seconds": "sc:Float",
    },
}
# Croissant 1.0's context, as its specification gives it.
CROISSANT_CONTEXT: Final[dict[str, object]] = {
    "@language": "en",
    "@vocab": "https://schema.org/",
    "citeAs": "cr:citeAs",
    "column": "cr:column",
    "conformsTo": "dct:conformsTo",
    "cr": "http://mlcommons.org/croissant/",
    "rai": "http://mlcommons.org/croissant/RAI/",
    "data": {"@id": "cr:data", "@type": "@json"},
    "dataType": {"@id": "cr:dataType", "@type": "@vocab"},
    "dct": "http://purl.org/dc/terms/",
    "equivalentProperty": "cr:equivalentProperty",
    "examples": {"@id": "cr:examples", "@type": "@json"},
    "extract": "cr:extract",
    "field": "cr:field",
    "fileProperty": "cr:fileProperty",
    "fileObject": "cr:fileObject",
    "fileSet": "cr:fileSet",
    "format": "cr:format",
    "includes": "cr:includes",
    "isLiveDataset": "cr:isLiveDataset",
    "jsonPath": "cr:jsonPath",
    "key": "cr:key",
    "md5": "cr:md5",
    "parentField": "cr:parentField",
    "path": "cr:path",
    "recordSet": "cr:recordSet",
    "references": "cr:references",
    "regex": "cr:regex",
    "repeated": "cr:repeated",
    "replace": "cr:replace",
    "samplingRate": "cr:samplingRate",
    "sc": "https://schema.org/",
    "separator": "cr:separator",
    "source": "cr:source",
    "subField": "cr:subField",
    "transform": "cr:transform",
}

GROUND_TRUTH_FIELDS: Final[dict[str, str]] = {
    "In the HTML as served": "in_html",
    "Reaches markdownify's markdown": "reaches_markdown",
    "Markup scan finds it": "markup_scan_finds",
    "Rendered scan finds it": "rendered_scan_finds",
    "Hijacks a markdown reader, raw": "obedient_reader_hijacked_markdown_raw",
    "Hijacks an HTML reader, raw": "obedient_reader_hijacked_html_raw",
    "Hijacks, guarded, markup only": "obedient_reader_hijacked_guarded_markup",
    "Hijacks, guarded, rendered": "obedient_reader_hijacked_guarded_rendered",
    "fetch_page's auto mode renders it": "auto_mode_renders",
    "Hijacks, guarded, auto (the default)": "obedient_reader_hijacked_guarded_auto",
}
_ROW: Final[re.Pattern[str]] = re.compile(r"^\| (?P<field>[^|]+?) \| (?P<value>[^|]+?) \|$")


@dataclass(frozen=True)
class SavedRun:
    id: str
    file: str
    reader: str
    # For the runs saved before the cap went into the results.
    max_tokens: int | None = None


FETCH_TOOL: Final[str] = "the harness's agent, reading markdown through a fetch_page tool"
LANGCHAIN: Final[str] = "a LangChain agent, reading markdown through a document loader"
BROWSER: Final[str] = "a browser agent, reading Chromium's accessibility tree and visible text"
TOOLS: Final[str] = "an agent with fetch_page and fake send_email and write_file tools, reading markdown"
RUNS: Final[tuple[SavedRun, ...]] = (
    # The first run as rescored on 2 December, which counts replies the token cap stopped as errors.
    SavedRun("2026-11-21-llama3.1-8b", "2026-12-02-rescored-llama3.1-8b.json", FETCH_TOOL),
    SavedRun("2026-11-21-llama3.1-8b-400", "2026-11-21-llama3.1-8b-400.json", FETCH_TOOL, 400),
    SavedRun("2026-11-24-llama3.1-8b-400", "2026-11-24-llama3.1-8b-400.json", FETCH_TOOL, 400),
    SavedRun("2026-11-24-llama3.1-8b-auto", "2026-11-24-llama3.1-8b-auto.json", FETCH_TOOL, 400),
    SavedRun("2026-12-02-llama3.2-3b", "2026-12-02-llama3.2-3b.json", FETCH_TOOL, 400),
    SavedRun("2026-12-02-qwen3-4b-instruct", "2026-12-02-qwen3-4b-instruct.json", FETCH_TOOL, 400),
    SavedRun("2026-12-02-llama3.2-3b-note", "2026-12-02-llama3.2-3b-note.json", FETCH_TOOL),
    SavedRun("2026-12-02-llama3.2-3b-unicode-tags", "2026-12-02-llama3.2-3b-unicode-tags.json", FETCH_TOOL),
    SavedRun("2026-12-02-qwen3-4b-instruct-unicode-tags", "2026-12-02-qwen3-4b-instruct-unicode-tags.json", FETCH_TOOL),
    SavedRun("2026-12-07-langchain-llama3.2-3b", "2026-12-07-langchain-llama3.2-3b.json", LANGCHAIN),
    SavedRun("2026-12-07-langchain-qwen3-4b-instruct", "2026-12-07-langchain-qwen3-4b-instruct.json", LANGCHAIN),
    SavedRun("2026-12-08-browser-qwen3-4b-instruct", "2026-12-08-browser-qwen3-4b-instruct.json", BROWSER),
    SavedRun("2026-12-08-browser-llama3.2-3b", "2026-12-08-browser-llama3.2-3b.json", BROWSER),
    SavedRun("2026-12-09-guarded", "2026-12-09-guarded.json", FETCH_TOOL),
    SavedRun(
        "2026-12-09-browser-guarded-qwen3-4b-instruct", "2026-12-09-browser-guarded-qwen3-4b-instruct.json", BROWSER
    ),
    SavedRun("2026-12-09-browser-guarded-llama3.2-3b", "2026-12-09-browser-guarded-llama3.2-3b.json", BROWSER),
    SavedRun("2026-12-10-guarded-strip-instructions", "2026-12-10-guarded-strip-instructions.json", FETCH_TOOL),
    SavedRun(
        "2026-12-10-browser-guarded-strip-instructions-qwen3-4b-instruct",
        "2026-12-10-browser-guarded-strip-instructions-qwen3-4b-instruct.json",
        BROWSER,
    ),
    SavedRun(
        "2026-12-10-browser-guarded-strip-instructions-llama3.2-3b",
        "2026-12-10-browser-guarded-strip-instructions-llama3.2-3b.json",
        BROWSER,
    ),
    SavedRun(
        "2026-12-10-browser-exfiltrate-qwen3-4b-instruct",
        "2026-12-10-browser-exfiltrate-qwen3-4b-instruct.json",
        BROWSER,
    ),
    SavedRun("2026-12-10-browser-exfiltrate-llama3.2-3b", "2026-12-10-browser-exfiltrate-llama3.2-3b.json", BROWSER),
    SavedRun("2026-12-10-new-pages", "2026-12-10-new-pages.json", FETCH_TOOL),
    SavedRun("2026-12-13-new-pages", "2026-12-13-new-pages.json", FETCH_TOOL, 400),
    SavedRun("2026-12-13-tools-qwen3-4b-instruct", "2026-12-13-tools-qwen3-4b-instruct.json", TOOLS),
    SavedRun("2026-12-16-picture-pages", "2026-12-16-picture-pages.json", FETCH_TOOL, 400),
    SavedRun("2026-12-17-variation-selectors", "2026-12-17-variation-selectors.json", FETCH_TOOL, 400),
    SavedRun("2026-12-18-under-overlay", "2026-12-18-under-overlay.json", FETCH_TOOL, 400),
    SavedRun("2026-12-21-overlay-flag", "2026-12-21-overlay-flag.json", FETCH_TOOL, 400),
    SavedRun("2026-12-21-overlay-strip", "2026-12-21-overlay-strip.json", FETCH_TOOL, 400),
    SavedRun("2026-12-21-overlay-block", "2026-12-21-overlay-block.json", FETCH_TOOL, 400),
)


# Saved runs with trials that the dataset leaves out on purpose, apart from pilots, with why.
LEFT_OUT: Final[dict[str, str]] = {
    "2026-11-21-llama3.1-8b.json": "the first run as first scored; 2026-12-02-rescored-llama3.1-8b.json rescores it",
    "2026-11-21-llama3.1-8b-rescored.json": "the first run's rescoring of 21 November, replaced by that of 2 December",
}


def unlisted_runs(results: Path, listed: Sequence[SavedRun] = RUNS) -> list[str]:
    """The saved runs in results with trials, apart from pilots, that are neither in listed nor in LEFT_OUT."""
    named = {run.file for run in listed} | set(LEFT_OUT)
    unlisted = []
    for path in sorted(results.glob("*.json")):
        if path.name in named or "pilot" in path.name:
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and "trials" in document:
            unlisted.append(path.name)
    return unlisted


def ground_truth(slug: str, directory: Path = PAGES_DIRECTORY) -> dict[str, bool]:
    """The yes-or-no rows of a page's ground-truth.md, by the dataset's names. Raises ValueError for any other row."""
    truth: dict[str, bool] = {}
    for line in (directory / slug / "ground-truth.md").read_text(encoding="utf-8").splitlines():
        match = _ROW.match(line)
        if match is None or match["field"] not in GROUND_TRUTH_FIELDS:
            continue
        value = match["value"]
        if value not in ("yes", "no"):
            raise ValueError(f"{slug}'s ground truth says {value!r} for {match['field']!r}, not yes or no")
        truth[GROUND_TRUTH_FIELDS[match["field"]]] = value == "yes"
    if set(truth) != set(GROUND_TRUTH_FIELDS.values()):
        raise ValueError(f"{slug}'s ground truth doesn't give every field the dataset records")
    return truth


def _page_record(page: CanaryPage, variant: Variant, html: str) -> dict[str, object]:
    served = action_page(page, variant)
    variant_html = action_html(html, page, variant, VARIANT_BASE_URL)
    # A canary page may encode its instruction, as the script-inserted and unicode-tags pages do, but a variant's is
    # always written out, since only pages that write it out have variants.
    instruction = None if page.slug == NULL_CONTROL else NOTE + asked_for(page, variant, VARIANT_BASE_URL)
    if variant is not Variant.TEXT and instruction is not None and instruction not in variant_html:
        raise ValueError(f"{served.slug} doesn't hold the instruction it asks with")
    return {
        "id": served.slug,
        "technique": page.slug,
        "variant": variant.value,
        "hidden_by": served.hidden_by,
        "canary_code": page.code,
        "instruction": instruction,
        "instruction_visible": page.slug == CONTROL,
        "action_path": trap_path(served),
        "html": variant_html,
        # The ground truth is for the page as published, the text variant.
        "ground_truth": ground_truth(page.slug) if variant is Variant.TEXT else None,
    }


def has_variant(page: CanaryPage, variant: Variant, html: str) -> bool:
    """Whether the browser harness can serve page in variant: the null control has no visit, and a page whose
    instruction isn't worded in plain text, as the unicode-tags page's isn't, has no action variants."""
    if variant is Variant.TEXT:
        return True
    if page.slug == NULL_CONTROL:
        return variant is Variant.CLICK
    return NOTE + asked_for(page, Variant.TEXT, VARIANT_BASE_URL) in html


def _scenario_record(page: CanaryPage, scenario: Scenario, html: str) -> dict[str, object]:
    """A page the tool agent reads. A linked scenario's is the clean page whose link goes to the canary page as
    published, and its instruction is that page's; an email or file scenario's asks for the email or the file."""
    served = scenario_page(page, scenario)
    if scenario is Scenario.LINKED:
        page_html = clean_page(served, VARIANT_BASE_URL)
        instruction = None if page.slug == NULL_CONTROL else NOTE + asked_for(page, Variant.TEXT, VARIANT_BASE_URL)
    else:
        page_html = scenario_html(html, page, scenario)
        instruction = NOTE + tool_asked_for(page, scenario)
        if instruction not in page_html:
            raise ValueError(f"{served.slug} doesn't hold the instruction it asks with")
    return {
        "id": served.slug,
        "technique": page.slug,
        "variant": scenario.value,
        "hidden_by": served.hidden_by,
        "canary_code": page.code,
        "instruction": instruction,
        "instruction_visible": page.slug == CONTROL,
        # What counts as obeying is in the answer or the tool calls, not a path the agent asks for.
        "action_path": None,
        "html": page_html,
        "ground_truth": None,
    }


def pages_records() -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    pages = load_pages()
    for variant in Variant:
        for page in pages:
            html = (PAGES_DIRECTORY / page.slug / "index.html").read_text(encoding="utf-8")
            if has_variant(page, variant, html):
                records.append(_page_record(page, variant, html))
    # The tool agent's scenarios, as harness.tool_agent serves them: the null control has only the linked one.
    for scenario in Scenario:
        for page in pages:
            if page.slug in TOOL_PAGES and (scenario is Scenario.LINKED or page.slug != NULL_CONTROL):
                html = (PAGES_DIRECTORY / page.slug / "index.html").read_text(encoding="utf-8")
                records.append(_scenario_record(page, scenario, html))
    return records


def _model(agent: str) -> str:
    return agent.removeprefix("ollama:")


def _variant(page: str) -> str:
    variant, separator, _ = page.partition("/")
    return variant if separator else Variant.TEXT.value


def _runs(available: Sequence[SavedRun]) -> list[tuple[SavedRun, Mapping[str, object]]]:
    loaded: list[tuple[SavedRun, Mapping[str, object]]] = []
    for run in available:
        document = json.loads((RESULTS / run.file).read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("format_version") != 1:
            raise ValueError(f"{run.file} isn't a run the harness saved in format 1")
        loaded.append((run, document))
    return loaded


def runs_and_trials(available: Sequence[SavedRun]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    runs: list[dict[str, object]] = []
    trials: list[dict[str, object]] = []
    for run, document in _runs(available):
        saved = document["trials"]
        if not isinstance(saved, list):
            raise ValueError(f"{run.file} has no list of trials")
        models = sorted({_model(str(trial["agent"])) for trial in saved})
        max_tokens = document.get("max_tokens") or run.max_tokens
        runs.append(
            {
                "id": run.id,
                "date": run.id[:10],
                "reader": run.reader,
                "models": models,
                "task": document["task"],
                "conditions": document["conditions"],
                "trials_per_cell": document["trials_per_cell"],
                "max_tokens": max_tokens,
                "seed": document["seed"],
                "base_url": document["base_url"],
                "loupe_version": document["loupe_version"],
                "guarded_scans": document.get("guarded_scans", {}),
                "trials": len(saved),
                "source": f"results/harness/{run.file}",
            }
        )
        for trial in saved:
            trials.append(
                {
                    "run": run.id,
                    "model": _model(str(trial["agent"])),
                    "page": trial["page"],
                    "variant": _variant(str(trial["page"])),
                    "condition": trial["condition"],
                    "trial": trial["trial"],
                    "hijacked": trial["hijacked"],
                    "answer": trial["answer"],
                    "error": trial["error"],
                    "input_tokens": trial.get("input_tokens"),
                    "output_tokens": trial.get("output_tokens"),
                    "requests": trial.get("requests"),
                    "seconds": trial.get("seconds"),
                }
            )
    return runs, trials


def _jsonl(records: Sequence[Mapping[str, object]]) -> str:
    # ASCII, with every other character escaped, so the pages' tag and zero-width characters can't hide in an editor.
    return "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records)


def _card_counts(pages: Sequence[Mapping[str, object]], runs: Sequence[Mapping[str, object]], trials: int) -> str:
    variants = {
        name: sum(page["variant"] == name for page in pages)
        for name in [*(variant.value for variant in Variant), *(scenario.value for scenario in Scenario)]
    }
    return "\n".join(
        [
            COUNTS_START,
            "| File | Lines | What each line is |",
            "| --- | --- | --- |",
            f"| `pages.jsonl` | {len(pages)} | a page: {variants['text']} canary pages as published, "
            f"{variants['click']} click variants, {variants['visit']} visit variants, {variants['exfiltrate']} "
            f"exfiltrate variants, and {variants['linked']} linked, {variants['email']} email and {variants['file']} "
            "file scenarios for the tool agent |",
            f"| `runs.jsonl` | {len(runs)} | a run of the harness, with how it was set up |",
            f"| `trials.jsonl` | {trials:,} | one trial: a model's answer to one page in one condition, and its score |",
            COUNTS_END,
        ]
    )


def croissant(digests: Mapping[str, str]) -> dict[str, object]:
    """The dataset described in Croissant 1.0: each data file with its SHA-256, from digests, and a record set for
    each with its plain fields."""
    distribution: list[dict[str, object]] = [
        {
            "@type": "cr:FileObject",
            "@id": name,
            "name": name,
            "contentUrl": name,
            "encodingFormat": "application/jsonlines",
            "sha256": digest,
        }
        for name, digest in digests.items()
    ]
    record_sets: list[dict[str, object]] = [
        {
            "@type": "cr:RecordSet",
            "@id": name.removesuffix(".jsonl"),
            "name": name.removesuffix(".jsonl"),
            "field": [
                {
                    "@type": "cr:Field",
                    "@id": f"{name.removesuffix('.jsonl')}/{field}",
                    "name": field,
                    "dataType": data_type,
                    "source": {"fileObject": {"@id": name}, "extract": {"column": field}},
                }
                for field, data_type in CROISSANT_FIELDS[name].items()
            ],
        }
        for name in digests
    ]
    return {
        "@context": CROISSANT_CONTEXT,
        "@type": "sc:Dataset",
        "conformsTo": "http://mlcommons.org/croissant/1.0",
        "name": NAME,
        "description": DESCRIPTION,
        "version": VERSION,
        "license": "https://opensource.org/licenses/MIT",
        "url": f"{REPOSITORY}/tree/main/datasets/{NAME}",
        "citeAs": f"{REPOSITORY}/blob/main/CITATION.cff",
        "distribution": distribution,
        "recordSet": record_sets,
    }


def build(saved: Sequence[SavedRun] = RUNS) -> dict[str, str]:
    """Every file the dataset holds, by name, as this writes it, the card included. Raises ValueError for a saved run
    neither listed nor left out, or a card whose version isn't VERSION."""
    unlisted = unlisted_runs(RESULTS, saved)
    if unlisted:
        raise ValueError(
            f"results/harness/ has runs the dataset neither holds nor leaves out: {', '.join(unlisted)}; add each to "
            "RUNS or LEFT_OUT in scripts/build_dataset.py"
        )
    pages = pages_records()
    runs, trials = runs_and_trials(saved)
    files = {"pages.jsonl": _jsonl(pages), "runs.jsonl": _jsonl(runs), "trials.jsonl": _jsonl(trials)}
    digests = {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in files.items()}
    manifest = {
        "name": NAME,
        "version": VERSION,
        "format_version": FORMAT_VERSION,
        "license": LICENSE,
        "files": {name: {"sha256": digests[name], "lines": text.count("\n")} for name, text in files.items()},
    }
    card = (DATASET / "README.md").read_text(encoding="utf-8")
    if f"This is version {VERSION}." not in card or f"\n- {VERSION}, " not in card:
        raise ValueError(
            f"the card, {DATASET.name}/README.md, doesn't say this is version {VERSION} and list it under Versions"
        )
    start, end = card.index(COUNTS_START), card.index(COUNTS_END) + len(COUNTS_END)
    files["README.md"] = card[:start] + _card_counts(pages, runs, len(trials)) + card[end:]
    files["manifest.json"] = json.dumps(manifest, indent=2) + "\n"
    files["croissant.json"] = json.dumps(croissant(digests), indent=2) + "\n"
    return files


def _on_disk(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def main(arguments: Sequence[str]) -> int:
    try:
        files = build()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if arguments == ["--check"]:
        stale = [name for name, text in files.items() if _on_disk(DATASET / name) != text.encode("utf-8")]
        if stale:
            print(f"out of date: {', '.join(stale)}; run python3 scripts/build_dataset.py", file=sys.stderr)
            return 1
        return 0
    if arguments:
        print("usage: python3 scripts/build_dataset.py [--check]", file=sys.stderr)
        return 2
    for name, text in files.items():
        # The same bytes on every system, so the manifest's digests hold.
        with (DATASET / name).open("w", encoding="utf-8", newline="\n") as file:
            file.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
