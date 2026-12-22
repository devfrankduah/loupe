"""docs/chrome-web-store.md against the extension it lists and the script that makes its images.

A permission added to the manifest, a new summary, a renamed privacy page or a new image has to reach the listing
text too, or these fail.
"""

from __future__ import annotations

import importlib.util
import json
import re
import struct
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("playwright")

ROOT = Path(__file__).resolve().parent.parent
LISTING = (ROOT / "docs" / "chrome-web-store.md").read_text(encoding="utf-8")
MANIFEST = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
# GitHub Pages publishes docs/ here, each markdown page as HTML.
PAGES = "https://devfrankduah.github.io/loupe/"
# The store takes the summary from the manifest's description and stops at this many characters.
SUMMARY_LIMIT = 132


def _load_images_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "loupe_build_store_images", ROOT / "scripts" / "build_store_images.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


images = _load_images_script()


def _png_header(width: int, height: int, colour_type: int) -> bytes:
    fields = struct.pack(">IIBBBBB", width, height, 8, colour_type, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(fields)) + b"IHDR" + fields + b"\0\0\0\0"


def test_the_listing_summary_is_the_manifest_description_within_the_stores_limit() -> None:
    description = MANIFEST["description"]
    assert len(description) <= SUMMARY_LIMIT
    assert f"\n> {description}\n" in LISTING


def test_the_listing_justifies_each_permission_the_manifest_asks_for_and_no_other() -> None:
    justified = re.findall(r"^\*\*Permission justification, `([^`]+)`:\*\*$", LISTING, re.MULTILINE)
    assert justified == MANIFEST["permissions"]


def test_the_privacy_policy_url_is_the_published_copy_of_the_extension_privacy_page() -> None:
    (url,) = re.findall(r"^\*\*Privacy policy URL:\*\* (\S+?),", LISTING, re.MULTILINE)
    assert url.startswith(PAGES) and url.endswith(".html")
    page = ROOT / "docs" / url.removeprefix(PAGES).replace(".html", ".md")
    assert page.name == "extension-privacy.md" and page.is_file()


def test_the_listing_names_every_image_the_script_makes_in_its_order() -> None:
    listed = re.findall(r"^\| `([^`]+\.png)` \|", LISTING, re.MULTILINE)
    assert listed == [image.name for image in images.IMAGES]


def test_an_image_of_the_wrong_size_is_refused() -> None:
    screenshot = images.WHAT_IT_FOUND
    assert images.checked(screenshot, _png_header(1280, 800, 2)) == _png_header(1280, 800, 2)
    for width, height in ((640, 400), (1280, 801), (2560, 1600)):
        with pytest.raises(ValueError, match="where the store takes 1280 by 800"):
            images.checked(screenshot, _png_header(width, height, 2))


def test_only_the_store_icon_may_have_an_alpha_channel() -> None:
    assert images.checked(images.ICON_IMAGE, _png_header(128, 128, 6))
    for colour_type in (4, 6):
        with pytest.raises(ValueError, match="alpha channel"):
            images.checked(images.PROMO_TILE, _png_header(440, 280, colour_type))
    with pytest.raises(ValueError, match="not a PNG"):
        images.checked(images.PROMO_TILE, b"\xff\xd8\xff\xe0" + bytes(40))
