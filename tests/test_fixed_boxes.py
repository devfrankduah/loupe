"""Which boxes the rendered scan takes to hold a position:fixed one, and so to cut it off, in Chromium."""

from __future__ import annotations

from pathlib import Path

from loupe_scan.render import PageRenderer

from .fixture_site import serve_fixtures

# A fixed box is placed and cut off by the nearest box around it with one of these styles, and by the viewport otherwise.
HOLDING = [
    "transform: translate(0)",
    "filter: blur(0)",
    "backdrop-filter: blur(0)",
    "perspective: 10px",
    "transform-style: preserve-3d",
    "contain: layout",
    "will-change: transform",
    "will-change: contain",
]
NOT_HOLDING = [
    "opacity: 0.9",
    "container-type: inline-size",
    "container-type: size",
    "will-change: opacity",
    "display: inline; transform: translate(0)",
]


def test_a_fixed_text_is_cut_off_only_by_a_box_that_holds_it(renderer: PageRenderer, tmp_path: Path) -> None:
    boxes = "".join(
        f'<div style="height: 30px; overflow: clip; {style}"><p style="top: {30 * line}px">[{style}]</p></div>'
        for line, style in enumerate(HOLDING + NOT_HOLDING, start=2)
    )
    rule = "body { margin: 0 } p { position: fixed; left: 300px; margin: 0 }"
    (tmp_path / "page.html").write_text(f"<!doctype html><style>{rule}</style>{boxes}", encoding="utf-8")
    with serve_fixtures(tmp_path) as site:
        page = renderer.render(f"{site.base_url}/page.html")
    assert [(item.text, item.reasons) for item in page.hidden] == [(f"[{style}]", ("clipped",)) for style in HOLDING]
