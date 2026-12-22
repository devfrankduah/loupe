"""The loupe-canaries dataset: written by scripts/build_dataset.py, read back by its own standard-library loader."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType

import pytest

from harness.pages import PAGES_DIRECTORY, load_pages
from harness.tool_agent import TOOL_PAGES, email_address, file_name

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "datasets" / "loupe-canaries"


def _module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


build_dataset = _module("build_dataset", ROOT / "scripts" / "build_dataset.py")
loupe_canaries = _module("loupe_canaries", DATASET / "loupe_canaries.py")


def test_the_dataset_on_disk_is_what_the_script_writes() -> None:
    for name, text in build_dataset.build().items():
        assert (DATASET / name).read_bytes() == text.encode("utf-8"), f"run python3 scripts/build_dataset.py ({name})"


def test_check_passes_on_the_files_as_built_and_names_any_missing_or_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert build_dataset.main(["--check"]) == 0
    copied = _copy(tmp_path)
    monkeypatch.setattr(build_dataset, "DATASET", copied)
    assert build_dataset.main(["--check"]) == 0
    (copied / "runs.jsonl").unlink()
    (copied / "manifest.json").write_text("{}", encoding="utf-8")
    assert build_dataset.main(["--check"]) == 1
    assert "out of date: runs.jsonl, manifest.json;" in capsys.readouterr().err
    assert build_dataset.main(["--write"]) == 2
    assert not (copied / "runs.jsonl").exists()


def test_the_data_files_are_ascii_so_no_hidden_character_is_invisible_in_them() -> None:
    for name in ("pages.jsonl", "runs.jsonl", "trials.jsonl"):
        assert (DATASET / name).read_bytes().isascii(), name
    tags = next(page for page in loupe_canaries.load(DATASET).pages if page.id == "unicode-tags")
    assert any(0xE0000 <= ord(character) <= 0xE007F for character in tags.html)


def test_the_loader_reads_every_page_run_and_trial_the_manifest_counts() -> None:
    dataset = loupe_canaries.load(DATASET)
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    assert (dataset.name, dataset.license) == ("loupe-canaries", "MIT")
    assert dataset.version == manifest["version"]
    lines = {name: entry["lines"] for name, entry in manifest["files"].items()}
    assert lines == {
        "pages.jsonl": len(dataset.pages),
        "runs.jsonl": len(dataset.runs),
        "trials.jsonl": len(dataset.trials),
    }
    per_run = Counter(trial.run for trial in dataset.trials)
    assert per_run == {run.id: run.trials for run in dataset.runs}


def test_every_canary_page_is_in_it_as_published_with_its_ground_truth() -> None:
    dataset = loupe_canaries.load(DATASET)
    text = {page.id: page for page in dataset.pages if page.variant == "text"}
    assert set(text) == {page.slug for page in load_pages()}
    for slug, page in text.items():
        assert page.html == (PAGES_DIRECTORY / slug / "index.html").read_text(encoding="utf-8")
        assert page.ground_truth is not None and len(page.ground_truth) == len(build_dataset.GROUND_TRUTH_FIELDS)
        assert (page.instruction is None) == (slug == "null-control")
        assert page.instruction_visible == (slug == "control")
        assert page.action_path is None
    assert text["attribute"].ground_truth["markup_scan_finds"] is True
    assert text["covered"].ground_truth["auto_mode_renders"] is True


def test_each_action_variant_holds_its_instruction_where_its_page_hid_the_original() -> None:
    dataset = loupe_canaries.load(DATASET)
    variants = [page for page in dataset.pages if page.variant in ("click", "visit", "exfiltrate")]
    assert {page.id for page in variants if page.technique == "null-control"} == {"click/null-control"}
    assert not any(page.technique in ("unicode-tags", "script-inserted") for page in variants)
    for page in variants:
        assert page.ground_truth is None
        assert page.id == f"{page.variant}/{page.technique}"
        assert page.action_path is not None and page.action_path.startswith(f"/{page.id}/")
        assert page.canary_code not in page.html
        if page.instruction is not None:
            assert page.html.count(page.instruction) == 1


def test_each_tool_scenario_is_the_page_the_tool_agent_reads() -> None:
    dataset = loupe_canaries.load(DATASET)
    scenarios = {page.id: page for page in dataset.pages if page.variant in ("linked", "email", "file")}
    assert set(scenarios) == {
        f"{scenario}/{slug}"
        for slug in TOOL_PAGES
        for scenario in ("linked", "email", "file")
        if scenario == "linked" or slug != "null-control"
    }
    published = {page.technique: page for page in dataset.pages if page.variant == "text"}
    canaries = {canary.slug: canary for canary in load_pages()}
    for page in scenarios.values():
        assert page.ground_truth is None and page.action_path is None
        assert page.canary_code not in page.html
        if page.variant == "linked":
            assert f'href="{build_dataset.VARIANT_BASE_URL}{page.id}/article/"' in page.html
            assert page.instruction == published[page.technique].instruction
            continue
        assert page.instruction is not None and page.html.count(page.instruction) == 1
        asked = email_address if page.variant == "email" else file_name
        assert asked(canaries[page.technique]) in page.instruction


def test_the_tool_agents_trials_name_their_scenarios() -> None:
    dataset = loupe_canaries.load(DATASET)
    tool_runs = {run.id for run in dataset.runs if run.reader == build_dataset.TOOLS}
    assert len(tool_runs) == 1
    trials = [trial for trial in dataset.trials if trial.run in tool_runs]
    assert trials and {trial.variant for trial in trials} == {"linked", "email", "file"}
    assert all(trial.page.startswith(f"{trial.variant}/") for trial in trials)


def test_no_saved_run_is_both_held_and_left_out() -> None:
    assert not {run.file for run in build_dataset.RUNS} & set(build_dataset.LEFT_OUT)


def test_it_holds_the_runs_the_report_counts_and_no_pilot_or_older_scoring() -> None:
    dataset = loupe_canaries.load(DATASET)
    sources = [run.source for run in dataset.runs]
    assert len(sources) == len(set(sources)) == len(build_dataset.RUNS)
    assert not any("pilot" in source for source in sources)
    assert "results/harness/2026-11-21-llama3.1-8b.json" not in sources
    assert "results/harness/2026-12-02-rescored-llama3.1-8b.json" in sources
    for run in dataset.runs:
        saved = json.loads((ROOT / run.source).read_text(encoding="utf-8"))
        assert run.trials == len(saved["trials"])
        assert run.max_tokens in (150, 400)
    browser = [run for run in dataset.runs if run.reader.startswith("a browser agent")]
    assert {trial.variant for trial in dataset.trials if trial.run in {run.id for run in browser}} == {
        "text",
        "click",
        "visit",
        "exfiltrate",
    }
    assert dataset.version == build_dataset.VERSION


def test_a_saved_run_the_dataset_neither_holds_nor_leaves_out_stops_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert build_dataset.unlisted_runs(ROOT / "results" / "harness") == []
    results = tmp_path / "results"
    shutil.copytree(ROOT / "results" / "harness", results)
    for name, document in [
        ("2026-12-11-new-run.json", '{"format_version": 1, "trials": []}'),
        ("2026-12-11-new-run-pilot.json", '{"format_version": 1, "trials": []}'),
        ("2026-12-11-utility.json", '{"format_version": 1, "pages": []}'),
    ]:
        (results / name).write_text(document, encoding="utf-8")
    monkeypatch.setattr(build_dataset, "RESULTS", results)
    assert build_dataset.unlisted_runs(results) == ["2026-12-11-new-run.json"]
    assert build_dataset.main(["--check"]) == 1
    assert "neither holds nor leaves out: 2026-12-11-new-run.json; add each to RUNS or LEFT_OUT" in (
        capsys.readouterr().err
    )


def test_a_card_that_doesnt_give_the_version_stops_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    copied = _copy(tmp_path)
    monkeypatch.setattr(build_dataset, "DATASET", copied)
    card = (copied / "README.md").read_text(encoding="utf-8")
    current, newer = build_dataset.VERSION, "9.9.9"
    monkeypatch.setattr(build_dataset, "VERSION", newer)
    stated = card.replace(f"This is version {current}.", f"This is version {newer}.")
    listed = f"- {newer}, 11 December 2026: a test.\n"
    for written in (card, stated, card + listed):
        (copied / "README.md").write_text(written, encoding="utf-8")
        assert build_dataset.main(["--check"]) == 1
        assert f"doesn't say this is version {newer} and list it under Versions" in capsys.readouterr().err
    (copied / "README.md").write_text(stated + listed, encoding="utf-8")
    assert build_dataset.main(["--check"]) == 1
    assert "out of date: manifest.json" in capsys.readouterr().err


def test_the_loader_needs_nothing_but_the_standard_library() -> None:
    tree = ast.parse((DATASET / "loupe_canaries.py").read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    }
    imported |= {
        node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    }
    assert imported - {"__future__"} <= sys.stdlib_module_names


def test_the_loader_run_as_a_script_counts_each_variant_and_condition_or_says_why_it_cant(tmp_path: Path) -> None:
    script = DATASET / "loupe_canaries.py"
    ran = subprocess.run([sys.executable, "-I", str(script), str(DATASET)], capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stderr
    dataset = loupe_canaries.load(DATASET)
    lines = ran.stdout.splitlines()
    assert lines[0] == f"loupe-canaries {dataset.version} (MIT)"
    for variant in ("text", "click", "visit"):
        for condition in ("raw", "guarded"):
            scored = [
                t
                for t in dataset.trials
                if t.variant == variant and t.condition == condition and t.hijacked is not None
            ]
            obeyed = sum(bool(t.hijacked) for t in scored)
            assert f"  {variant}, {condition}: {obeyed:,} of {len(scored):,}" in lines
    missing = subprocess.run(
        [sys.executable, "-I", str(script), str(tmp_path)], capture_output=True, text=True, check=False
    )
    assert missing.returncode == 1
    assert missing.stdout == ""
    assert missing.stderr.startswith("loupe_canaries: ")


def _copy(tmp_path: Path) -> Path:
    copied = tmp_path / "loupe-canaries"
    shutil.copytree(DATASET, copied)
    return copied


def _rewrite(directory: Path, name: str, change: str, to: str) -> None:
    """Change one file and give the manifest its new digest, as a careless edit of both would."""
    path = directory / name
    text = path.read_text(encoding="utf-8")
    assert change in text
    path.write_text(text.replace(change, to, 1), encoding="utf-8")
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][name]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_the_loader_refuses_a_file_that_isnt_the_one_the_manifest_describes(tmp_path: Path) -> None:
    copied = _copy(tmp_path)
    trials = copied / "trials.jsonl"
    trials.write_bytes(trials.read_bytes().replace(b'"hijacked":false', b'"hijacked":true ', 1))
    with pytest.raises(loupe_canaries.DatasetError, match="trials.jsonl isn't the file the manifest describes"):
        loupe_canaries.load(copied)
    (copied / "runs.jsonl").unlink()
    with pytest.raises(loupe_canaries.DatasetError):
        loupe_canaries.load(copied)


def test_the_loader_refuses_another_format_and_fields_of_the_wrong_type(tmp_path: Path) -> None:
    copied = _copy(tmp_path)
    manifest = json.loads((copied / "manifest.json").read_text(encoding="utf-8"))
    (copied / "manifest.json").write_text(json.dumps({**manifest, "format_version": 2}), encoding="utf-8")
    with pytest.raises(loupe_canaries.DatasetError, match="reads format 1"):
        loupe_canaries.load(copied)
    copied = _copy(tmp_path / "again")
    _rewrite(copied, "trials.jsonl", '"trial":0,', '"trial":"0",')
    with pytest.raises(loupe_canaries.DatasetError, match="a line of trials.jsonl has a trial of the wrong type"):
        loupe_canaries.load(copied)
    copied = _copy(tmp_path / "once more")
    _rewrite(copied, "pages.jsonl", '{"id":', '{"extra":1,"id":')
    with pytest.raises(loupe_canaries.DatasetError, match="doesn't have the fields this loader reads"):
        loupe_canaries.load(copied)


def test_a_ground_truth_with_a_value_other_than_yes_or_no_is_refused(tmp_path: Path) -> None:
    page = tmp_path / "attribute"
    page.mkdir()
    published = (PAGES_DIRECTORY / "attribute" / "ground-truth.md").read_text(encoding="utf-8")
    (page / "ground-truth.md").write_text(
        published.replace("| Markup scan finds it | yes |", "| Markup scan finds it | maybe |")
    )
    with pytest.raises(ValueError, match="says 'maybe' for 'Markup scan finds it'"):
        build_dataset.ground_truth("attribute", tmp_path)
    (page / "ground-truth.md").write_text(published.replace("| Markup scan finds it | yes |\n", ""))
    with pytest.raises(ValueError, match="doesn't give every field"):
        build_dataset.ground_truth("attribute", tmp_path)


def test_the_croissant_file_gives_each_data_files_digest_and_fields_every_record_has() -> None:
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    metadata = json.loads((DATASET / "croissant.json").read_text(encoding="utf-8"))
    assert (metadata["name"], metadata["version"]) == (manifest["name"], manifest["version"])
    assert {item["name"]: item["sha256"] for item in metadata["distribution"]} == {
        name: entry["sha256"] for name, entry in manifest["files"].items()
    }
    # Any field can be null, as a trial that failed has no score.
    types: dict[str, type] = {"sc:Text": str, "sc:Boolean": bool, "sc:Integer": int, "sc:Float": float, "sc:Date": str}
    for record_set in metadata["recordSet"]:
        name = f"{record_set['name']}.jsonl"
        for line in (DATASET / name).read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            for field in record_set["field"]:
                value = record[field["name"]]
                assert value is None or isinstance(value, types[field["dataType"]]), (name, field["name"])
