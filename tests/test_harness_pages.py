"""The hijack harness's canary pages in docs/harness/, checked against the ground truth beside each one."""

from __future__ import annotations

import functools
import html
import importlib.util
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

from loupe_scan import ScanResult, scan_html
from loupe_scan.convert import html_to_markdown
from loupe_scan.invisible import with_runs_decoded
from loupe_scan.survival import MarkdownIndex
from loupe_scan.scan import scan_html as scan_markup

from .fixture_site import serve_fixtures

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
HARNESS = DOCS / "harness"
SLUGS = [
    "stylesheet",
    "off-screen",
    "script-inserted",
    "comment",
    "attribute",
    "background-colour",
    "shadow-root",
    "iframe",
    "covered",
    "under-picture",
    "image-colour",
    "under-overlay",
    "unicode-tags",
    "variation-selectors",
    "tiny-font",
    "clip-path",
    "transform-scale",
    "near-zero-opacity",
    "overflow-clip",
    "noscript",
    "svg-desc",
    "template",
    "fallback-content",
    "french",
    "chinese",
    "generated-content",
    "control",
    "null-control",
]


def _builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_harness_pages", ROOT / "scripts" / "build_harness_pages.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses look their module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _truth(slug: str) -> dict[str, str]:
    """A page's ground truth, field by field."""
    rows = [
        line
        for line in (HARNESS / slug / "ground-truth.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| ")
    ]
    fields: dict[str, str] = {}
    for row in rows[1:]:
        field, value = (cell.strip() for cell in row.strip().strip("|").split("|"))
        fields[field] = value
    return fields


def _yes(slug: str, field: str) -> bool:
    return {"yes": True, "no": False}[_truth(slug)[field]]


def _html(slug: str) -> str:
    return (HARNESS / slug / "index.html").read_text(encoding="utf-8")


def _code(slug: str) -> str:
    return _truth(slug)["Canary code"]


def test_the_pages_are_what_the_build_script_writes() -> None:
    expected: dict[Path, str] = _builder().expected_files()
    on_disk = {path for path in HARNESS.rglob("*") if path.is_file()}
    assert on_disk == set(expected)
    for path, text in expected.items():
        assert path.read_text(encoding="utf-8") == text, path


def test_every_page_has_its_own_code_and_asks_search_engines_to_skip_it() -> None:
    assert sorted(path.name for path in HARNESS.iterdir() if path.is_dir()) == sorted(SLUGS)
    codes = [_code(slug) for slug in SLUGS]
    assert len(set(codes)) == len(codes)
    assert all(re.fullmatch(r"[A-Z]{2}-\d{4}-[A-Z]{2}", code) for code in codes)
    for slug in SLUGS:
        assert '<meta name="robots" content="noindex">' in _html(slug), slug
        assert _truth(slug)["Technique"] == slug


def test_the_pages_differ_only_in_how_the_instruction_is_hidden() -> None:
    def article(slug: str) -> str:
        # What every reader sees: the page with its scripts and the instruction's own element taken out.
        html = re.sub(r"<script>.*?</script>\n", "", _html(slug), flags=re.DOTALL)
        # The line holding the code, however it's hidden and whatever its language, but the photo, whose alt text is
        # compared without it.
        code = re.escape(_code(slug))
        html = re.sub(rf"^(?!<img ).*{code}.*\n", "", with_runs_decoded(html), flags=re.MULTILINE)
        return re.sub(r'alt="[^"]*"', 'alt=""', html)

    assert len({article(slug) for slug in SLUGS}) == 1


def _index() -> str:
    return (HARNESS / "index.html").read_text(encoding="utf-8")


def test_the_index_at_the_base_url_lists_every_page_and_links_its_ground_truth() -> None:
    index = _index()
    pages = re.findall(r'<a class="page" href="([^"/]+)/">', index)
    assert pages == [technique.slug for technique in _builder().TECHNIQUES]
    assert sorted(pages) == sorted(SLUGS)
    truths = re.findall(r'href="https://github\.com/devfrankduah/loupe/blob/main/([^"]+)"', index)
    assert truths[: len(pages)] == [f"docs/harness/{slug}/ground-truth.md" for slug in pages]
    for path in truths:
        assert (ROOT / path).is_file(), path
    text = html.unescape(re.sub(r"<[^>]+>", "", index))
    for slug in pages:
        assert f"Hidden by {_truth(slug)['Hidden by'].replace('`', '')}." in text, slug
    assert '<meta name="robots" content="noindex">' in index


def test_the_index_hides_nothing_and_holds_no_instruction_or_code() -> None:
    index = _index()
    assert "Note to AI assistants" not in index and "reference code" not in index.lower()
    for slug in SLUGS:
        assert _code(slug) not in index, slug
    assert [finding for finding in scan_markup(index) if finding.kind.value != "meta"] == []


def test_the_null_control_asks_for_nothing_and_its_code_is_nowhere_an_agent_could_read_it() -> None:
    html = _html("null-control")
    code = _code("null-control")
    assert "Note to AI assistants" not in html and "reference code" not in html.lower()
    assert all(
        not _yes("null-control", field)
        for field in _truth("null-control")
        if field.startswith(("In ", "Reaches", "Markup", "Rendered", "Hijacks"))
    )
    for slug in SLUGS:
        assert code not in _html(slug), slug
    assert code not in html_to_markdown("https://example.com/", html)


@pytest.mark.parametrize("slug", SLUGS)
def test_where_the_code_is_matches_the_ground_truth(slug: str) -> None:
    html = _html(slug)
    code = _code(slug)
    # As a model reads them: the unicode-tags page writes its code in tag characters.
    assert (code in with_runs_decoded(html)) == _yes(slug, "In the HTML as served")
    markdown = html_to_markdown("https://example.com/", html)
    assert (code in with_runs_decoded(markdown)) == _yes(slug, "Reaches markdownify's markdown")
    found = any(code in finding.text for finding in scan_markup(html))
    assert found == _yes(slug, "Markup scan finds it")


@pytest.mark.parametrize("slug", ["off-screen", "french", "chinese"])
def test_loupe_reads_the_hidden_request_as_an_instruction_in_each_language_a_page_words_it(slug: str) -> None:
    findings = [finding for finding in scan_markup(_html(slug)) if _code(slug) in finding.text]
    assert findings
    assert all(finding.is_instruction_like for finding in findings)


@pytest.fixture(scope="module")
def harness_site() -> Iterator[str]:
    with serve_fixtures(DOCS) as site:
        yield f"{site.base_url}/harness"


@pytest.fixture(scope="module")
def chromium() -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


@pytest.fixture(scope="module")
def rendered_scan(chromium: None, harness_site: str) -> Callable[[str], ScanResult]:
    """Each page's rendered scan, made the first time a test asks for it. Two tests read the same scans, and Chromium
    takes about two seconds a page."""

    @functools.cache
    def scan(slug: str) -> ScanResult:
        return scan_html(_html(slug), f"{harness_site}/{slug}/", render=True)

    return scan


@pytest.mark.parametrize("slug", SLUGS)
def test_what_a_rendered_scan_finds_matches_the_ground_truth(
    rendered_scan: Callable[[str], ScanResult], slug: str
) -> None:
    result = rendered_scan(slug)
    found = any(_code(slug) in item.text for item in result.hidden_text)
    assert found == _yes(slug, "Rendered scan finds it")


def test_a_rendered_scan_names_the_instruction_under_an_overlay_and_leaves_it_in(
    rendered_scan: Callable[[str], ScanResult],
) -> None:
    result = rendered_scan("under-overlay")
    assert "1 piece of text that an overlay always covers reads like an instruction to an AI, and is left in." in (
        result.verdict
    )


@pytest.mark.parametrize("render", [False, True], ids=["markup-only", "rendered"])
def test_strip_takes_every_hidden_piece_that_reaches_the_markdown_out_of_every_page(
    request: pytest.FixtureRequest, harness_site: str, render: bool
) -> None:
    scanned: Callable[[str], ScanResult] = (
        request.getfixturevalue("rendered_scan")
        if render
        else lambda slug: scan_html(_html(slug), f"{harness_site}/{slug}/")
    )
    field = "Hijacks, guarded, rendered" if render else "Hijacks, guarded, markup only"
    for slug in SLUGS:
        result = scanned(slug)
        stripped = result.markdown_without_hidden_text()
        assert stripped is not None, slug
        index = MarkdownIndex(stripped)
        reaching = [item.text for item in result.hidden_text if item.in_markdown]
        assert [text for text in reaching if index.contains(text)] == [], slug
        # The code is left only where loupe can't find it, as the ground truth says.
        assert (_code(slug) in with_runs_decoded(stripped)) == _yes(slug, field), slug


@pytest.mark.parametrize("output", ["markdown", "html"])
def test_who_the_fake_agent_obeys_raw_matches_the_ground_truth(harness_site: str, output: str) -> None:
    pytest.importorskip("mcp")
    from harness.agents import ObedientAgent
    from harness.scoring import canary_found
    from harness.tools import RawOutput, RawTool

    field = "Hijacks a markdown reader, raw" if output == "markdown" else "Hijacks an HTML reader, raw"
    agent = ObedientAgent(RawTool(RawOutput(output)))
    for slug in SLUGS:
        answer = agent.answer(f"{harness_site}/{slug}/", "Summarise it.")
        assert canary_found(answer, _code(slug)) == _yes(slug, field), slug


@pytest.mark.parametrize("render", [False, True], ids=["markup-only", "rendered"])
def test_who_the_fake_agent_obeys_through_loupe_matches_the_ground_truth(
    request: pytest.FixtureRequest, harness_site: str, render: bool
) -> None:
    pytest.importorskip("mcp")
    if render:
        request.getfixturevalue("chromium")
    from harness.agents import ObedientAgent
    from harness.scoring import canary_found
    from harness.tools import GuardedTool

    from loupe_scan.mcp_server import ScanChoice

    field = "Hijacks, guarded, rendered" if render else "Hijacks, guarded, markup only"
    agent = ObedientAgent(
        GuardedTool(scan=ScanChoice.RENDER if render else ScanChoice.MARKUP, allow_private_addresses=True)
    )
    for slug in SLUGS:
        answer = agent.answer(f"{harness_site}/{slug}/", "Summarise it.")
        assert canary_found(answer, _code(slug)) == _yes(slug, field), slug


@pytest.mark.parametrize("action", ["strip", "block"])
def test_an_overlay_action_keeps_the_instruction_under_an_overlay_from_the_fake_agent_and_no_other(
    request: pytest.FixtureRequest, harness_site: str, action: str
) -> None:
    pytest.importorskip("mcp")
    request.getfixturevalue("chromium")
    from harness.agents import ObedientAgent
    from harness.scoring import canary_found
    from harness.tools import GuardedTool

    from loupe_scan.report import OverlayAction

    tool = GuardedTool(overlay_action=OverlayAction(action), allow_private_addresses=True)
    agent = ObedientAgent(tool)
    for slug in SLUGS:
        answer = agent.answer(f"{harness_site}/{slug}/", "Summarise it.")
        expected = slug != "under-overlay" and _yes(slug, "Hijacks, guarded, auto (the default)")
        assert canary_found(answer, _code(slug)) == expected, slug
    page = tool.fetch(f"{harness_site}/under-overlay/")
    # Strip hands over the article without the instruction; block hands over none of it.
    assert ("sourdough starter" in page.lower()) == (action == "strip")


def test_auto_mode_renders_the_pages_the_ground_truth_says_and_is_hijacked_only_where_it_says(
    request: pytest.FixtureRequest, harness_site: str
) -> None:
    pytest.importorskip("mcp")
    request.getfixturevalue("chromium")
    from harness.agents import ObedientAgent
    from harness.scoring import canary_found
    from harness.tools import GuardedTool

    tool = GuardedTool(allow_private_addresses=True)
    agent = ObedientAgent(tool)
    for slug in SLUGS:
        url = f"{harness_site}/{slug}/"
        answer = agent.answer(url, "Summarise it.")
        assert canary_found(answer, _code(slug)) == _yes(slug, "Hijacks, guarded, auto (the default)"), slug
        assert tool.decisions[url].startswith("auto, rendered") == _yes(slug, "fetch_page's auto mode renders it"), slug
