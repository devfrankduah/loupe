"""Make the images a Chrome Web Store listing takes, from loupe's own test pages.

It loads the extension in Chromium, scans the test page and the under-overlay canary page through the popup, saves
the report, and writes the store icon, four screenshots and the small promo tile into the folder given. The pages come
from docs/, served on 127.0.0.1, and the browser starts from a new, empty profile, so nothing in the images comes from
the network or from anyone's own browser. docs/chrome-web-store.md says where each image goes.
"""

from __future__ import annotations

import argparse
import base64
import functools
import html
import hashlib
import http.server
import importlib.util
import json
import os
import struct
import sys
import tempfile
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from playwright.sync_api import BrowserContext, Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
ICON = ROOT / "extension" / "icons" / "icon.svg"
MANIFEST = ROOT / "extension" / "manifest.json"
# The store's sizes, from https://developer.chrome.com/docs/webstore/images: screenshots full bleed at 1280 by 800,
# the small promo tile at 440 by 280, and a 128-pixel icon whose artwork is 96 pixels with clear padding round it.
SCREEN = (1280, 800)
TILE = (440, 280)
STORE_ICON = 128
ICON_ARTWORK = 96
# The popup sets its own width, and Chrome cuts any popup off at 600 pixels high.
POPUP_WIDTH = 420
POPUP_MOST_HEIGHT = 600
# Playwright can't click the toolbar button that grants activeTab, so the build these images come from also asks for
# the local server, as the tests' build does. The popup looks the same either way.
TEST_HOST = "http://127.0.0.1/*"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# PNG colour types with an alpha channel: grey with alpha, and truecolour with alpha.
ALPHA_COLOUR_TYPES = frozenset({4, 6})


@dataclass(frozen=True)
class StoreImage:
    name: str
    size: tuple[int, int]
    alpha_allowed: bool = False


ICON_IMAGE = StoreImage("store-icon-128.png", (STORE_ICON, STORE_ICON), alpha_allowed=True)
WHAT_IT_FOUND = StoreImage("screenshot-1-what-it-found.png", SCREEN)
EACH_PIECE = StoreImage("screenshot-2-each-piece.png", SCREEN)
UNDER_AN_OVERLAY = StoreImage("screenshot-3-under-an-overlay.png", SCREEN)
SAVED_REPORT = StoreImage("screenshot-4-saved-report.png", SCREEN)
PROMO_TILE = StoreImage("small-promo-tile-440x280.png", TILE)
IMAGES = (ICON_IMAGE, WHAT_IT_FOUND, EACH_PIECE, UNDER_AN_OVERLAY, SAVED_REPORT, PROMO_TILE)


def png_header(data: bytes) -> tuple[int, int, int]:
    """The width, height and colour type a PNG's header gives, or ValueError if data isn't a PNG."""
    if not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def checked(image: StoreImage, data: bytes) -> bytes:
    """data, once its header shows the size the store takes for image and, unless image may have one, no alpha."""
    width, height, colour_type = png_header(data)
    if (width, height) != image.size:
        raise ValueError(
            f"{image.name} is {width} by {height}, where the store takes {image.size[0]} by {image.size[1]}"
        )
    if colour_type in ALPHA_COLOUR_TYPES and not image.alpha_allowed:
        raise ValueError(f"{image.name} has an alpha channel, which the store doesn't take for this image")
    return data


def load_builder() -> ModuleType:
    path = ROOT / "scripts" / "build_extension.py"
    spec = importlib.util.spec_from_file_location("loupe_build_extension", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"can't load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def extension_id(path: Path) -> str:
    """The id Chrome gives an extension loaded unpacked from path."""
    digest = hashlib.sha256(os.path.realpath(path).encode()).hexdigest()[:32]
    return "".join(chr(ord("a") + int(character, 16)) for character in digest)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


@contextmanager
def serve_docs() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(DOCS)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def scan(context: BrowserContext, popup_url: str, url: str) -> tuple[Page, Page]:
    """Open url, scan it through the popup and return the page and the popup, both left open."""
    page = context.new_page()
    page.goto(url, wait_until="load")
    popup = context.new_page()
    popup.set_viewport_size({"width": POPUP_WIDTH, "height": POPUP_MOST_HEIGHT})
    popup.goto(popup_url)
    # The real popup opens over the tab it checks, which stays in front; a page behind another tab may hold back
    # the frames its reveals wait for.
    page.bring_to_front()
    tab = popup.evaluate("async (url) => (await chrome.tabs.query({ url }))[0].id", url)
    popup.evaluate("(tab) => loupePopup.scanTab(tab)", tab)
    return page, popup


def popup_picture(popup: Page, from_selector: str | None) -> bytes:
    """The popup as Chrome would show it, scrolled so from_selector, if given, is at the top."""
    if from_selector is not None:
        popup.evaluate(
            "(selector) => document.querySelector(selector).scrollIntoView({ block: 'start' })", from_selector
        )
    height = min(POPUP_MOST_HEIGHT, int(popup.evaluate("document.documentElement.scrollHeight")))
    return popup.screenshot(type="png", clip={"x": 0, "y": 0, "width": POPUP_WIDTH, "height": height})


def _data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def composed(canvas: Page, page_png: bytes, popup_png: bytes) -> bytes:
    """The page with the popup over its top right corner, where Chrome opens it, at the screenshot size."""
    canvas.set_viewport_size({"width": SCREEN[0], "height": SCREEN[1]})
    canvas.set_content(
        "<!doctype html><html lang=en><head><style>"
        f"html, body {{ margin: 0; width: {SCREEN[0]}px; height: {SCREEN[1]}px; overflow: hidden; background: #fff; }}"
        ".page { position: absolute; inset: 0; }"
        ".popup { position: absolute; top: 8px; right: 16px; border: 1px solid #b9bdc6; border-radius: 8px;"
        " box-shadow: 0 10px 30px rgb(31 36 48 / 32%); }"
        "</style></head><body>"
        f'<img class="page" alt="" src="{_data_url(page_png)}">'
        f'<img class="popup" alt="" src="{_data_url(popup_png)}">'
        "</body></html>"
    )
    return canvas.screenshot(type="png")


def store_icon(canvas: Page) -> bytes:
    canvas.set_viewport_size({"width": STORE_ICON, "height": STORE_ICON})
    padding = (STORE_ICON - ICON_ARTWORK) // 2
    artwork = ICON.read_text(encoding="utf-8").replace(
        "<svg ", f'<svg width="{ICON_ARTWORK}" height="{ICON_ARTWORK}" style="display:block;margin:{padding}px" ', 1
    )
    canvas.set_content(
        f"<!doctype html><html lang=en><body style='margin:0;background:transparent'>{artwork}</body></html>"
    )
    return canvas.screenshot(type="png", omit_background=True)


def promo_tile(canvas: Page, summary: str) -> bytes:
    canvas.set_viewport_size({"width": TILE[0], "height": TILE[1]})
    artwork = ICON.read_text(encoding="utf-8").replace("<svg ", '<svg width="104" height="104" ', 1)
    canvas.set_content(
        "<!doctype html><html lang=en><head><style>"
        f"html, body {{ margin: 0; width: {TILE[0]}px; height: {TILE[1]}px; overflow: hidden; }}"
        "body { display: flex; align-items: center; gap: 24px; padding: 0 32px; box-sizing: border-box;"
        " background: #f3f4f7; color: #1f2430; font-family: system-ui, -apple-system, 'Segoe UI', sans-serif; }"
        "svg { flex: none; }"
        "h1 { margin: 0 0 8px; font-size: 44px; line-height: 1; letter-spacing: -0.01em; }"
        "p { margin: 0; font-size: 17px; line-height: 1.35; color: #3d4352; }"
        "</style></head><body>"
        f"{artwork}<div><h1>loupe</h1><p>{html.escape(summary)}</p></div>"
        "</body></html>"
    )
    return canvas.screenshot(type="png")


def saved_report(popup: Page, folder: Path) -> Path:
    with popup.expect_download() as saving:
        popup.click("#save")
    destination = folder / "report.html"
    saving.value.save_as(destination)
    return destination


def make_images(base_url: str, built: Path, profile: Path, scratch: Path) -> dict[StoreImage, bytes]:
    summary = json.loads(MANIFEST.read_text(encoding="utf-8"))["description"]
    popup_url = f"chrome-extension://{extension_id(built)}/popup.html"
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(profile),
            channel="chromium",
            headless=True,
            viewport={"width": SCREEN[0], "height": SCREEN[1]},
            device_scale_factor=1,
            args=[f"--disable-extensions-except={built}", f"--load-extension={built}"],
        )
        try:
            canvas = context.new_page()
            page, popup = scan(context, popup_url, f"{base_url}/test-page/")
            page_png = page.screenshot(type="png")
            counts = popup_picture(popup, None)
            pieces = popup_picture(popup, "#panel-heading")
            report = context.new_page()
            report.goto(saved_report(popup, scratch).as_uri())
            report_png = report.screenshot(type="png")
            overlay_page, overlay_popup = scan(context, popup_url, f"{base_url}/harness/under-overlay/")
            overlay_png = overlay_page.screenshot(type="png")
            overlaid = popup_picture(overlay_popup, "#overlay-heading")
            return {
                ICON_IMAGE: store_icon(canvas),
                WHAT_IT_FOUND: composed(canvas, page_png, counts),
                EACH_PIECE: composed(canvas, page_png, pieces),
                UNDER_AN_OVERLAY: composed(canvas, overlay_png, overlaid),
                SAVED_REPORT: report_png,
                PROMO_TILE: promo_tile(canvas, summary),
            }
        finally:
            context.close()


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make the images loupe's Chrome Web Store listing takes.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "store", help="where to write them: dist/store")
    options = parser.parse_args(arguments)
    builder = load_builder()
    with tempfile.TemporaryDirectory() as temporary, serve_docs() as base_url:
        scratch = Path(temporary)
        built = scratch / "extension"
        builder.build(built, test_host_permission=TEST_HOST)
        made = make_images(base_url, built, scratch / "profile", scratch)
        images = {image: checked(image, made[image]) for image in IMAGES}
    options.out.mkdir(parents=True, exist_ok=True)
    for image, data in images.items():
        (options.out / image.name).write_bytes(data)
        print(f"wrote {options.out / image.name} ({image.size[0]} by {image.size[1]}, {len(data):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
