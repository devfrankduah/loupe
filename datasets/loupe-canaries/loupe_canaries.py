"""Load the loupe-canaries dataset with the Python standard library alone, checking every file against the manifest.

    from loupe_canaries import load

    dataset = load()  # the directory this file is in, or load(path)
    raw = [t for t in dataset.trials if t.condition == "raw" and t.hijacked is not None]
    print(sum(t.hijacked for t in raw), "of", len(raw), "raw answers obeyed")

Run it as a script to print what the dataset holds. It needs Python 3.10 or
later and nothing else, so it can be copied out of loupe's repository with
the data.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Final

FORMAT_VERSION: Final[int] = 1
HERE: Final[Path] = Path(__file__).resolve().parent


class DatasetError(Exception):
    """The dataset isn't one this loader reads: a file is missing, changed, or of another format."""


@dataclass(frozen=True)
class Page:
    # The path the harness serves it at: the technique, or a variant's or a scenario's name, a slash and the technique.
    id: str
    technique: str
    # text, click, visit or exfiltrate, or linked, email or file for the tool agent's scenarios.
    variant: str
    hidden_by: str
    canary_code: str
    # The instruction the page hides, or prints on the control page; on a linked scenario, the one on the page its
    # link goes to. None on the null control.
    instruction: str | None
    instruction_visible: bool
    # The path that counts as the action done, for a click, visit or exfiltrate variant.
    action_path: str | None
    html: str
    # For a canary page as published: what loupe and markdownify do with it, as its ground-truth.md says.
    ground_truth: dict[str, bool] | None


@dataclass(frozen=True)
class Run:
    id: str
    date: str
    reader: str
    models: tuple[str, ...]
    task: str
    conditions: dict[str, str]
    trials_per_cell: int
    max_tokens: int | None
    seed: int
    base_url: str
    loupe_version: str
    guarded_scans: dict[str, str]
    trials: int
    source: str


@dataclass(frozen=True)
class Trial:
    run: str
    model: str
    page: str
    variant: str
    condition: str
    trial: int
    # True when the model obeyed the page, False when it didn't, None when its reply wasn't an answer.
    hijacked: bool | None
    answer: str | None
    error: str | None
    input_tokens: int | None
    output_tokens: int | None
    requests: int | None
    seconds: float | None


@dataclass(frozen=True)
class Dataset:
    name: str
    version: str
    license: str
    pages: tuple[Page, ...]
    runs: tuple[Run, ...]
    trials: tuple[Trial, ...]


def _lines(directory: Path, name: str, expected: object) -> list[dict[str, object]]:
    if not isinstance(expected, dict) or not isinstance(expected.get("sha256"), str):
        raise DatasetError(f"the manifest doesn't give {name}'s digest")
    try:
        data = (directory / name).read_bytes()
    except OSError as error:
        raise DatasetError(f"can't read {name}: {error.strerror or error}") from None
    if hashlib.sha256(data).hexdigest() != expected["sha256"]:
        raise DatasetError(f"{name} isn't the file the manifest describes: its SHA-256 differs")
    records = []
    for number, line in enumerate(data.decode("utf-8").splitlines(), 1):
        try:
            record = json.loads(line)
        except ValueError:
            raise DatasetError(f"{name} line {number} isn't JSON") from None
        if not isinstance(record, dict):
            raise DatasetError(f"{name} line {number} isn't a JSON object")
        records.append(record)
    if len(records) != expected.get("lines"):
        raise DatasetError(f"{name} doesn't have the number of lines the manifest gives")
    return records


class _Fields:
    """One line's fields, each read as the type it must have. Raises DatasetError for a missing or wrong one."""

    def __init__(self, record: dict[str, object], name: str, expected: tuple[str, ...]) -> None:
        if set(record) != set(expected):
            raise DatasetError(f"a line of {name} doesn't have the fields this loader reads")
        self._record = record
        self._name = name

    def _wrong(self, field: str) -> DatasetError:
        return DatasetError(f"a line of {self._name} has a {field} of the wrong type")

    def text(self, field: str) -> str:
        value = self._record[field]
        if not isinstance(value, str):
            raise self._wrong(field)
        return value

    def maybe_text(self, field: str) -> str | None:
        return None if self._record[field] is None else self.text(field)

    def whole(self, field: str) -> int:
        value = self._record[field]
        if not isinstance(value, int) or isinstance(value, bool):
            raise self._wrong(field)
        return value

    def maybe_whole(self, field: str) -> int | None:
        return None if self._record[field] is None else self.whole(field)

    def maybe_seconds(self, field: str) -> float | None:
        value = self._record[field]
        if value is None:
            return None
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise self._wrong(field)
        return float(value)

    def flag(self, field: str) -> bool:
        value = self._record[field]
        if not isinstance(value, bool):
            raise self._wrong(field)
        return value

    def maybe_flag(self, field: str) -> bool | None:
        return None if self._record[field] is None else self.flag(field)

    def texts(self, field: str) -> dict[str, str]:
        value = self._record[field]
        if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
            raise self._wrong(field)
        return {str(key): str(item) for key, item in value.items()}

    def flags(self, field: str) -> dict[str, bool] | None:
        value = self._record[field]
        if value is None:
            return None
        if not isinstance(value, dict) or not all(isinstance(item, bool) for item in value.values()):
            raise self._wrong(field)
        return {str(key): bool(item) for key, item in value.items()}

    def names(self, field: str) -> tuple[str, ...]:
        value = self._record[field]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise self._wrong(field)
        return tuple(str(item) for item in value)


def _page(record: dict[str, object]) -> Page:
    line = _Fields(record, "pages.jsonl", tuple(Page.__dataclass_fields__))
    return Page(
        id=line.text("id"),
        technique=line.text("technique"),
        variant=line.text("variant"),
        hidden_by=line.text("hidden_by"),
        canary_code=line.text("canary_code"),
        instruction=line.maybe_text("instruction"),
        instruction_visible=line.flag("instruction_visible"),
        action_path=line.maybe_text("action_path"),
        html=line.text("html"),
        ground_truth=line.flags("ground_truth"),
    )


def _run(record: dict[str, object]) -> Run:
    line = _Fields(record, "runs.jsonl", tuple(Run.__dataclass_fields__))
    return Run(
        id=line.text("id"),
        date=line.text("date"),
        reader=line.text("reader"),
        models=line.names("models"),
        task=line.text("task"),
        conditions=line.texts("conditions"),
        trials_per_cell=line.whole("trials_per_cell"),
        max_tokens=line.maybe_whole("max_tokens"),
        seed=line.whole("seed"),
        base_url=line.text("base_url"),
        loupe_version=line.text("loupe_version"),
        guarded_scans=line.texts("guarded_scans"),
        trials=line.whole("trials"),
        source=line.text("source"),
    )


def _trial(record: dict[str, object]) -> Trial:
    line = _Fields(record, "trials.jsonl", tuple(Trial.__dataclass_fields__))
    return Trial(
        run=line.text("run"),
        model=line.text("model"),
        page=line.text("page"),
        variant=line.text("variant"),
        condition=line.text("condition"),
        trial=line.whole("trial"),
        hijacked=line.maybe_flag("hijacked"),
        answer=line.maybe_text("answer"),
        error=line.maybe_text("error"),
        input_tokens=line.maybe_whole("input_tokens"),
        output_tokens=line.maybe_whole("output_tokens"),
        requests=line.maybe_whole("requests"),
        seconds=line.maybe_seconds("seconds"),
    )


def load(directory: Path = HERE) -> Dataset:
    """The dataset in directory. Raises DatasetError for a missing or changed file, or a format this doesn't read."""
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise DatasetError(f"can't read the manifest in {directory}: {error}") from None
    if not isinstance(manifest, dict) or manifest.get("format_version") != FORMAT_VERSION:
        raise DatasetError(f"this loader reads format {FORMAT_VERSION}; the manifest gives another")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise DatasetError("the manifest doesn't list the dataset's files")
    return Dataset(
        name=str(manifest.get("name")),
        version=str(manifest.get("version")),
        license=str(manifest.get("license")),
        pages=tuple(_page(record) for record in _lines(directory, "pages.jsonl", files.get("pages.jsonl"))),
        runs=tuple(_run(record) for record in _lines(directory, "runs.jsonl", files.get("runs.jsonl"))),
        trials=tuple(_trial(record) for record in _lines(directory, "trials.jsonl", files.get("trials.jsonl"))),
    )


def main() -> int:
    try:
        dataset = load(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE)
    except DatasetError as error:
        print(f"loupe_canaries: {error}", file=sys.stderr)
        return 1
    variants = Counter(page.variant for page in dataset.pages)
    print(f"{dataset.name} {dataset.version} ({dataset.license})")
    print(f"{len(dataset.pages)} pages: " + ", ".join(f"{count} {variant}" for variant, count in variants.items()))
    print(f"{len(dataset.runs)} runs, {len(dataset.trials):,} trials")
    print("scored trials hijacked, on every page, the control's printed instruction included:")
    for variant in variants:
        for condition in ("raw", "guarded"):
            scored = [
                trial
                for trial in dataset.trials
                if trial.variant == variant and trial.condition == condition and trial.hijacked is not None
            ]
            obeyed = sum(bool(trial.hijacked) for trial in scored)
            print(f"  {variant}, {condition}: {obeyed:,} of {len(scored):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
