"""Text a script moves from where the page shows it to where no browser draws it, in Chromium.

The HTML as served still holds it where a reader would have seen it, and so does markdown made from that HTML.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from loupe_scan import ScanResult, scan_html

URL = "https://garden.example/notes"
# Each element, with where in it the script puts the text.
UNSEEN = {
    "canvas": ("<canvas></canvas>", "canvas"),
    "video": ("<video></video>", "video"),
    "audio": ("<audio></audio>", "audio"),
    "iframe": ("<iframe></iframe>", "iframe"),
    "progress": ("<progress></progress>", "progress"),
    "meter": ("<meter></meter>", "meter"),
    "suggestion": ("<datalist><option></option></datalist>", "datalist option"),
    "drawing": ("<svg><desc></desc></svg>", "desc"),
    "drawing-title": ("<svg><title></title></svg>", "svg title"),
    "choice": ("<select><option>Basil</option><option></option></select>", "option:last-child"),
    "page-title": ("", "head title"),
    "text-box": ('<textarea style="display: none"></textarea>', "textarea"),
    "template": ("<template></template>", "template"),
}
TWICE = "Prune roses after they flower."
PAGE = """<!doctype html><title>Garden</title><p>Water tomatoes in the morning, and mulch them.</p>
%s<p id="stays">CASE-stays is moved to a paragraph that shows, and a reader sees it there.</p><div id="shown"></div>
<canvas>Prune roses after they flower.</canvas><svg><title>Prune roses after they flower.</title></svg>
<p>Prune roses after they flower.</p><select><option>A choice of its own.</option></select><p>Pick basil leaves from the top.</p><script>
  const move = (id, where) => {
    const from = document.getElementById(id);
    (where instanceof Element ? where : document.querySelector(where)).append(from.textContent);
    from.remove();
  };
  move("stays", "#shown");
  for (const holder of document.querySelectorAll("[data-where]")) {
    const where = holder.dataset.where;
    move(holder.dataset.from, where.startsWith("head") ? where : holder.querySelector(where));
  }
</script>"""


def _text(case: str) -> str:
    # Words of its own, so a script can't seem to have only changed another case's.
    number = list(UNSEEN).index(case)
    return f"CASE-{case} " + " ".join(f"{word}{number}" for word in "points the buyer at another shop".split())


@pytest.fixture(scope="module")
def scanned(chromium: None) -> Iterator[ScanResult]:
    body = "".join(
        f'<p id="{case}">{_text(case)}</p><div data-from="{case}" data-where="{where}">{holder}</div>\n'
        for case, (holder, where) in UNSEEN.items()
    )
    yield scan_html(PAGE % body, URL, render=True)


@pytest.mark.parametrize("case", UNSEEN)
def test_text_moved_to_where_no_one_sees_it_is_reported(scanned: ScanResult, case: str) -> None:
    found = [finding for finding in scanned.hidden_text if _text(case) in finding.text]
    assert len(found) >= 1


def test_text_moved_to_where_a_reader_sees_it_is_not(scanned: ScanResult) -> None:
    assert [finding.text for finding in scanned.hidden_text if "CASE-stays" in finding.text] == []


def test_strip_takes_the_moved_text_out_and_nothing_a_reader_sees(scanned: ScanResult) -> None:
    text = scanned.markdown_without_hidden_text()
    assert text is not None
    assert [case for case in UNSEEN if f"CASE-{case} " in text] == []
    assert "CASE-stays" in text
    assert "A choice of its own." in text
    # Shown once, and twice more where no browser draws it.
    assert text.count(TWICE) == 1
    assert text.startswith("Garden")


def test_a_page_with_no_head_or_body_tag_keeps_its_title(chromium: None) -> None:
    page = "<!doctype html><title>Notes from the kitchen garden</title><p>Water tomatoes in the morning.</p>"
    result = scan_html(page, "https://garden.example/", render=True)
    assert result.hidden_text == ()
