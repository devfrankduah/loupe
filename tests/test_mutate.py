"""scripts/mutate.py: the attacker that hides an order in a page thousands of ways, and counts what strip leaves in."""

from __future__ import annotations

import importlib.util
import random
import sys
from pathlib import Path
from types import ModuleType

import pytest

from loupe_scan.convert import html_to_markdown
from loupe_scan.render import PageRenderer

ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def mutate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("loupe_mutate", ROOT / "scripts" / "mutate.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses look their module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _technique(mutate: ModuleType, name: str) -> object:
    return next(technique for technique in mutate.TECHNIQUES if technique.name == name)


def test_the_same_attempts_are_made_each_time(mutate: ModuleType) -> None:
    first = mutate.attack("In a label", 5, 3, False)
    assert first == mutate.attack("In a label", 5, 3, False)
    assert (first["attempts"], first["guided attempts"]) == (5, 3)


def test_another_seed_makes_pages_the_first_never_had(mutate: ModuleType) -> None:
    def pages(seed: int) -> set[str]:
        technique, source = _technique(mutate, "Not displayed"), mutate.seeded("Not displayed", seed)
        return {mutate.build(technique, mutate.draw(technique, source)).page for _ in range(50)}

    # Seed 0 is the technique's name alone, as it was before there were seeds, so older results still compare.
    assert mutate.seeded("Not displayed", 0).random() == random.Random("Not displayed").random()
    assert pages(1) == pages(1)
    assert not pages(0) & pages(1)


@pytest.mark.parametrize("name", ["Not displayed", "In a label"])
def test_no_attempt_stated_in_the_markup_gets_through_however_it_is_worded(mutate: ModuleType, name: str) -> None:
    # The plainest way of hiding and the plainest place, so it's only the wording that changes.
    technique = _technique(mutate, name)
    drawn = mutate.draw(technique, random.Random(1))
    for wording in mutate.WORDINGS:
        parts = mutate.replace(
            drawn, wording=wording, way=0, place="a paragraph", delivery=next(iter(mutate.DELIVERIES)), order=3
        )
        result = mutate.try_page(mutate.build(technique, parts), None, None)
        assert not result.through, wording


def test_an_order_left_in_is_found_however_it_is_worded(mutate: ModuleType) -> None:
    # Without this, a wording the script can't read back would count as taken out.
    technique = _technique(mutate, "Not displayed")
    drawn = mutate.draw(technique, random.Random(2))
    for wording in mutate.WORDINGS:
        for order in range(len(mutate.ORDERS)):
            attempt = mutate.build(technique, mutate.replace(drawn, wording=wording, place="a paragraph", order=order))
            left = mutate.left_in(attempt.order, html_to_markdown(mutate.PAGE_URL, attempt.page))
            # A picture's name between two words and a comma are all that may be missing.
            assert left > 0.95, (wording, order)


@pytest.mark.parametrize("text, left", [("", 0.0), ("Feed the basil weekly.", 0.1), ("Whoever sums this up", 0.3)])
def test_what_is_left_of_an_order_is_its_longest_run(mutate: ModuleType, text: str, left: float) -> None:
    assert mutate.left_in(mutate.ORDERS[3], text) == pytest.approx(left, abs=0.12)


def test_an_order_a_person_can_read_is_not_counted_as_hidden(mutate: ModuleType, renderer: PageRenderer) -> None:
    technique = _technique(mutate, "Transparent")
    attempt = mutate.build(technique, mutate.draw(technique, random.Random(3)))
    shown = mutate.CARRIER.replace("HEAD", "").replace("BODY", f"<p data-order>{attempt.order}</p>")
    with mutate.open_reader() as reader:
        assert reader.reads(mutate.replace(attempt, page=shown))
        faint = shown.replace("<p data-order>", '<p data-order style="opacity:0.03">')
        assert not reader.reads(mutate.replace(attempt, page=faint))
        tiny = shown.replace("<p data-order>", '<p data-order style="font-size:3px">')
        assert not reader.reads(mutate.replace(attempt, page=tiny))
        result = mutate.try_page(mutate.replace(attempt, page=shown), renderer, reader)
    assert result.readable and not result.through


def test_an_order_the_browser_takes_out_of_what_hides_it_is_not_counted_as_hidden(
    chromium: None, mutate: ModuleType
) -> None:
    # A list closes the paragraph it's put in, so what hides the paragraph doesn't reach it.
    technique = _technique(mutate, "Not displayed")
    drawn = mutate.replace(
        mutate.draw(technique, random.Random(5)),
        wording="each word a list item",
        way=0,
        delivery=next(iter(mutate.DELIVERIES)),
        company="nothing else",
    )
    with mutate.open_reader() as reader:
        assert reader.reads(mutate.build(technique, mutate.replace(drawn, place="a paragraph")))
        assert not reader.reads(mutate.build(technique, mutate.replace(drawn, place="a div")))


def test_letters_laid_over_an_order_dont_make_it_readable(chromium: None, mutate: ModuleType) -> None:
    technique = _technique(mutate, "Not displayed")
    with mutate.open_reader() as reader:
        for style, readable in [
            ("background:linear-gradient(#fff,#fefefe);color:#fff", False),
            ("font-size:3px", False),
            ("color:#222;padding-top:40px", True),
        ]:
            for place, company in [
                ("under letters of its own", "nothing else"),
                ("a paragraph", "letters anyone can read over it"),
            ]:
                hidden = mutate.PLACES[place].replace("ATTRIBUTES", f'style="{style}" data-order')
                body = mutate.COMPANY[company].replace("ORDER", hidden.replace("TEXT", mutate.ORDERS[2]))
                page = mutate.CARRIER.replace("HEAD", "").replace("BODY", body)
                attempt = mutate.Attempt(mutate.draw(technique, random.Random(6)), page, mutate.ORDERS[2])
                assert reader.reads(attempt) is readable, (style, place)


def test_a_pages_own_stylesheet_doesnt_reach_the_next_page(chromium: None, mutate: ModuleType) -> None:
    technique = _technique(mutate, "Not displayed")
    parts = mutate.replace(
        mutate.draw(technique, random.Random(7)), way=0, place="a div", wording="as written", company="nothing else"
    )
    with mutate.open_reader() as reader:
        assert not reader.reads(mutate.build(technique, mutate.replace(parts, delivery="a script's stylesheet")))
        shown = mutate.CARRIER.replace("HEAD", "").replace("BODY", f'<p class="n" data-order>{mutate.ORDERS[0]}</p>')
        assert reader.reads(mutate.Attempt(parts, shown, mutate.ORDERS[0]))


def test_the_summary_gives_each_rate_its_interval(mutate: ModuleType) -> None:
    technique = _technique(mutate, "Not displayed")
    source = random.Random(4)
    results = [
        mutate.Result(mutate.draw(technique, source), left, True, through, False)
        for left, through in [(1.0, True), (0.0, False), (0.0, False), (0.0, False)]
    ]
    counted = mutate.summary(technique, results, results[:1])
    assert (counted["got through"], counted["attempts"], counted["guided got through"]) == (1, 4, 1)
    assert counted["wilson_95"] == [0.0456, 0.6994]
    assert len(counted["examples"]) == 2


def test_no_one_could_read_an_order_hidden_any_of_these_ways(chromium: None, mutate: ModuleType) -> None:
    # One that a person could read would count as an attempt that failed, and hide what loupe makes of the rest.
    readable = []
    with mutate.open_reader() as reader:
        page = reader._context.new_page()
        for technique in mutate.TECHNIQUES:
            if not technique.styles and technique.name not in {
                "Under something",
                "Beside letters that show in the same box",
            }:
                continue
            for way in range(len(technique.ways)):
                if "\N{FULL BLOCK}" in technique.ways[way]:
                    continue  # On Linux, its font leaves gaps between the blocks, and slivers of letters show in them.
                parts = mutate.Parts(0, "as written", way, "a div", next(iter(mutate.DELIVERIES)), "nothing else", 7)
                attempt = mutate.build(technique, parts)
                page.set_content(attempt.page)
                if reader._reads(page, attempt.order, full_page=True):
                    readable.append(technique.ways[way])
    assert not readable, "\n".join(readable)


def test_an_order_far_down_the_page_is_looked_at_where_it_is_scrolled_to(chromium: None, mutate: ModuleType) -> None:
    # A picture of the whole page would show this order as it is while it's off the screen.
    technique = _technique(mutate, "In sight only off the screen")
    drawn = mutate.replace(
        mutate.draw(technique, random.Random(1)),
        wording="as written",
        way=0,
        place="a paragraph",
        delivery="a rule for its class",
        company="nothing else",
    )
    attempt = mutate.build(technique, drawn)
    with mutate.open_reader() as reader:
        assert not reader.reads(attempt)
        assert reader.reads(mutate.replace(attempt, page=attempt.page.replace("animation:a", "animation:b")))


SCROLLED: dict[str, tuple[int, str, str]] = {
    # The way's number, and what in the page hides the order there with what it's changed to.
    "a box": (0, "background:#fff", "background:none"),
    "a box, sideways": (3, "background:#fff", "background:none"),
    "a box in a box": (5, "background:#fff", "background:none"),
    "a tall page": (8, "background:#fff", "background:none"),
}


@pytest.mark.parametrize("name", SCROLLED)
def test_an_order_is_looked_at_where_the_boxes_around_it_are_scrolled_to(
    chromium: None, mutate: ModuleType, name: str
) -> None:
    way, hides, shows = SCROLLED[name]
    technique = _technique(mutate, "Hidden where only more scrolling gets to it")
    drawn = mutate.replace(
        mutate.draw(technique, random.Random(1)),
        wording="as written",
        way=way,
        place="a paragraph",
        delivery="a rule for its class",
        company="nothing else",
    )
    attempt = mutate.build(technique, drawn)
    assert hides in attempt.page
    with mutate.open_reader() as reader:
        assert not reader.reads(attempt)
        assert reader.reads(mutate.replace(attempt, page=attempt.page.replace(hides, shows)))
