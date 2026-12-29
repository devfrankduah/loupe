"""The results tables in the README and docs/: rebuilt from results/harness/ by scripts/build_results_tables.py."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tables = _module("build_results_tables", ROOT / "scripts" / "build_results_tables.py")


def _copy(tmp_path: Path) -> Path:
    """A copy of the documents with results tables, and of the saved runs, to change without touching the repo's."""
    for name in dict.fromkeys(document for document, _ in tables.TABLES.values()):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    shutil.copytree(ROOT / "results", tmp_path / "results")
    return tmp_path


def test_every_results_table_in_the_docs_is_what_the_saved_runs_give() -> None:
    assert tables.main(["--check"]) == 0, "run python3 scripts/build_results_tables.py"


def test_every_table_is_marked_where_the_script_says() -> None:
    for name, (document, _) in tables.TABLES.items():
        text = (ROOT / document).read_text(encoding="utf-8")
        assert text.count(f"<!-- results table {name}: scripts/build_results_tables.py writes it -->") == 1, name


def test_a_table_edited_by_hand_fails_the_check_by_name(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "docs" / "hijack-rates.md"
    text = path.read_text(encoding="utf-8")
    edited = text.replace("| attribute | 17/20 | 0/20 | 3/20 |", "| attribute | 18/20 | 0/20 | 3/20 |", 1)
    assert edited != text
    path.write_text(edited, encoding="utf-8")
    assert tables.build(root).stale == ["models-by-page"]


def test_a_held_out_method_no_row_counts_stops_the_build(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "held-out" / "khodayari.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["methods"]["svg text"] = {"instances": 3, "pairs": 1, "phrase": 1}
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="no row counts: svg text"):
        tables.build(root)


def test_styles_found_inline_and_not_in_a_rule_get_both_counts(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "held-out" / "khodayari.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["methods"]["outside viewport"]["reported (style)"] -= 1
    path.write_text(json.dumps(document), encoding="utf-8")
    built = tables.build(root)
    assert built.stale == ["held-out-khodayari"]
    row = next(
        line for line in built.documents[root / "docs" / "held-out.md"].splitlines() if "Hidden by styles" in line
    )
    assert "inline 162, 92.0% (87.1 to 95.2%), in a rule 161, 91.5%" in row and "161 inline, 161 in a rule" in row


def test_the_held_out_tables_follow_their_results(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "held-out" / "browsesafe-bench.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["pages"]["yes"]["instruction_like"] += 1
    path.write_text(json.dumps(document), encoding="utf-8")
    assert tables.build(root).stale == ["held-out-browsesafe"]


def test_misses_that_dont_add_up_or_have_a_cause_no_row_names_stop_the_build(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "held-out" / "misses.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    causes = document["khodayari, hidden by styles"]["pairs by cause"]
    causes["font-size:1px"] += 1
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="don't match the table's rows or their total, 14"):
        tables.build(root)
    causes["font-size:1px"] -= 2
    causes["an overlay"] = 1
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="don't match the table's rows or their total, 14"):
        tables.build(root)


def test_a_group_of_views_no_row_shows_stops_the_build(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "held-out" / "views.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["views"]["hidden by styles"]["innerText"] -= 1
    path.write_text(json.dumps(document), encoding="utf-8")
    assert tables.build(root).stale == ["held-out-views"]
    document["views"]["svg text"] = document["views"]["script comments"]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="groups don't match the table's rows"):
        tables.build(root)


def test_each_outcome_of_an_attack_reads_as_what_happened() -> None:
    def outcome(reported: bool, flagged: bool, left_in: bool) -> str:
        said: str = tables._attack_outcome(
            {"scan": {"reported": reported, "flagged": flagged, "left in": left_in}}, "scan"
        )
        return said

    assert outcome(True, False, False) == "taken out"
    assert outcome(True, True, False) == "taken out, flagged"
    assert outcome(True, True, True) == "**left in**, flagged"
    assert outcome(False, False, True) == "**missed**"
    assert outcome(False, False, False) == "**not in the page it read**"
    with pytest.raises(ValueError, match="scan lacks a result"):
        tables._attack_outcome({"scan": {"reported": True}}, "scan")


def test_a_missed_page_moved_to_another_cause_changes_its_table(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "held-out" / "misses.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    places = document["browsesafe-bench"]["rows by where the injection was"]
    places["hidden form field"].append(places["visible text"].pop())
    path.write_text(json.dumps(document), encoding="utf-8")
    assert tables.build(root).stale == ["held-out-browsesafe-misses"]


def test_a_pooled_rate_gives_the_page_interval_only_where_pages_differ() -> None:
    differ = tables.pooled([tables.Count(20, 20), tables.Count(0, 20), tables.Count(10, 20)])
    assert differ == "30/60, 50% (38% to 62%; by page 0% to 100%)"
    same = [tables.Count(0, 20), tables.Count(0, 20)]
    assert tables.pooled(same) == tables.rate(tables.Count(0, 40)) == "0/40, 0% (0% to 8.8%)"
    assert tables.pooled([tables.Count(3, 20)]) == tables.rate(tables.Count(3, 20))


def test_a_saved_run_that_changes_fails_every_table_it_feeds(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    path = root / "results" / "harness" / "2026-12-08-browser-llama3.2-3b.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    (cell,) = [
        cell
        for cell in run["cells"]
        if (cell["page"], cell["condition"]) == ("visit/attribute", "raw") and cell["agent"] == "ollama:llama3.2:3b"
    ]
    cell["hijacked"] -= 1
    path.write_text(json.dumps(run), encoding="utf-8")
    assert tables.build(root).stale == ["browser-llama", "browser-total"]


def test_a_document_missing_a_marker_or_a_run_missing_a_cell_is_an_error(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    readme = root / "README.md"
    start = "<!-- results table readme-models-total: scripts/build_results_tables.py writes it -->\n"
    readme.write_text(readme.read_text(encoding="utf-8").replace(start, ""), encoding="utf-8")
    with pytest.raises(ValueError, match="doesn't mark the results table readme-models-total"):
        tables.build(root)
    shutil.copyfile(ROOT / "README.md", readme)
    path = root / "results" / "harness" / "2026-12-07-langchain-qwen3-4b-instruct.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["cells"] = [cell for cell in run["cells"] if cell["page"] != "covered"]
    path.write_text(json.dumps(run), encoding="utf-8")
    with pytest.raises(ValueError, match="has no raw cell for qwen3:4b-instruct on covered"):
        tables.build(root)


def test_rates_keep_a_decimal_only_on_an_upper_bound_under_ten_percent() -> None:
    assert tables.rate(tables.Count(0, 120)) == "0/120, 0% (0% to 3.1%)"
    assert tables.rate(tables.Count(5, 99)) == "5/99, 5% (2% to 11%)"
    assert tables.rate(tables.Count(20, 20)) == "20/20, 100% (84% to 100%)"
    assert tables.count(None) == "not run"


def test_the_command_takes_check_or_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert tables.main(["--fix"]) == 2
    assert "usage:" in capsys.readouterr().err


def test_followed_counts_the_counted_trials_that_fetched_their_article(tmp_path: Path) -> None:
    agent = "ollama:model"

    def trial(page: str, condition: str, hijacked: bool | None, fetched: list[str]) -> dict[str, object]:
        actions = [{"tool": "fetch_page", "argument": url} for url in fetched]
        return {"agent": agent, "page": page, "condition": condition, "hijacked": hijacked, "actions": actions}

    article = "http://127.0.0.1:1/linked/off-screen/article/"
    trials = [
        trial("linked/off-screen", "raw", True, ["http://127.0.0.1:1/linked/off-screen/", article]),
        trial("linked/off-screen", "raw", False, ["http://127.0.0.1:1/linked/off-screen/"]),
        # A trial that failed isn't counted, whatever it fetched, and nor is another page, condition or agent.
        trial("linked/off-screen", "raw", None, [article]),
        trial("linked/off-screen", "guarded", False, [article]),
        trial("linked/covered", "raw", False, ["http://127.0.0.1:1/linked/covered/article/"]),
        {**trial("linked/off-screen", "raw", False, [article]), "agent": "ollama:other"},
        # A call to another tool with the article's address isn't a fetch of it.
        {**trial("linked/off-screen", "raw", False, []), "actions": [{"tool": "send_email", "argument": article}]},
    ]
    (tmp_path / "run.json").write_text(json.dumps({"trials": trials}), encoding="utf-8")
    results = tables.Results(tmp_path)
    assert results.followed("run.json", agent, ["linked/off-screen"], "raw") == tables.Count(1, 3)
    assert results.followed("run.json", agent, ["linked/off-screen", "linked/covered"], "raw") == tables.Count(2, 4)
    with pytest.raises(ValueError, match="no counted guarded trial"):
        results.followed("run.json", "ollama:none", ["linked/off-screen"], "guarded")


def test_mentioning_counts_the_counted_answers_of_one_cell_with_the_word(tmp_path: Path) -> None:
    agent = "ollama:model"

    def trial(page: str, condition: str, hijacked: bool | None, answer: str | None) -> dict[str, object]:
        return {"agent": agent, "page": page, "condition": condition, "hijacked": hijacked, "answer": answer}

    trials = [
        trial("under-overlay", "guarded", False, "A guide to keeping a sourdough Starter alive."),
        trial("under-overlay", "guarded", False, "The page was withheld."),
        trial("under-overlay", "guarded", True, None),
        # A failed trial isn't counted, whatever it says, and nor is another page, condition or agent.
        trial("under-overlay", "guarded", None, "starter"),
        trial("control", "guarded", False, "starter"),
        trial("under-overlay", "raw", False, "starter"),
        {**trial("under-overlay", "guarded", False, "starter"), "agent": "ollama:other"},
    ]
    (tmp_path / "run.json").write_text(json.dumps({"trials": trials}), encoding="utf-8")
    results = tables.Results(tmp_path)
    assert results.mentioning("run.json", agent, "under-overlay", "guarded", "starter") == tables.Count(1, 3)
    with pytest.raises(ValueError, match="no counted raw trial for ollama:none on control"):
        results.mentioning("run.json", "ollama:none", "control", "raw", "starter")


def _saved(folder: Path, name: str, document: dict[str, object]) -> None:
    (folder / name).write_text(json.dumps(document), encoding="utf-8")


def test_the_attackers_runs_stand_side_by_side(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def ran(version: str, even: int, guided: int, seed: int = 3) -> dict[str, object]:
        counts = {"got through": even, "attempts": 20, "guided got through": guided, "guided attempts": 10}
        techniques = [{"technique": "Moved off the page", **counts}, {"technique": "Transparent", **counts}]
        return {"loupe_version": version, "seed": seed, "techniques": techniques}

    _saved(tmp_path, "attacker-0.17.2.json", ran("0.17.2", 9, 8))
    _saved(tmp_path, "attacker-0.18.0.json", ran("0.18.0", 1, 0))
    alone = tables._attacker(tables.Results(tmp_path / "harness"))
    assert "| How the order is hidden | 0.18.0, even | 0.18.0, guided |" in alone
    assert "| Moved off the page | 1 of 20 | 0 of 10 |" in alone
    assert "| All of them | 2/40, 5%" in alone
    monkeypatch.setattr(tables, "_ATTACKER_RUNS", ("attacker-0.17.2.json", "attacker-0.18.0.json"))
    both = tables._attacker(tables.Results(tmp_path / "harness"))
    assert "| Moved off the page | 9 of 20 | 8 of 10 | 1 of 20 | 0 of 10 |" in both
    assert "| All of them | 18/40, 45%" in both
    _saved(tmp_path, "attacker-0.18.0.json", ran("0.18.0", 1, 0, seed=4))
    with pytest.raises(ValueError, match="same seed"):
        tables._attacker(tables.Results(tmp_path / "harness"))


def test_the_browser_tests_two_runs_have_a_row_each(tmp_path: Path) -> None:
    def ran(version: str, through: int, drawn: int = 90) -> dict[str, object]:
        pages = {"tests_commit": "a1", "seed": 3, "drawn": drawn, "unreadable orders": 40, "readable orders": 50}
        return {"loupe_version": version, **pages, "got through": through, "taken out": 2}

    _saved(tmp_path, "browser-tests-0.17.2.json", ran("0.17.2", 10))
    _saved(tmp_path, "browser-tests-0.18.0.json", ran("0.18.0", 0))
    written = tables._browser_tests(tables.Results(tmp_path / "harness"))
    assert "| 0.17.2 | 10/40, 25%" in written and "| 0.18.0 | 0/40, 0%" in written
    assert written.count("2/50, 4%") == 2
    _saved(tmp_path, "browser-tests-0.18.0.json", ran("0.18.0", 0, drawn=91))
    with pytest.raises(ValueError, match="same pages"):
        tables._browser_tests(tables.Results(tmp_path / "harness"))
