"""Build loupe's browser extension from extension/ and the Python package, and optionally zip it.

The extension runs the rendered scan's visibility checks in the page, so it
copies src/loupe_scan/visibility.js unchanged instead of keeping a copy of its
own. Everything else it shares with the Python package, such as the
instruction phrases, the invisible characters and the finding kinds, it reads
from loupe_scan here and writes into rules.js, so the two can't drift apart.
The report the popup saves takes the HTML report's styles and its
Content-Security-Policy from the package the same way.

Run from the repository root:
  python3 scripts/build_extension.py              # build/extension, to load unpacked
  python3 scripts/build_extension.py --zip        # and dist/loupe-extension-VERSION.zip
  python3 scripts/build_extension.py --browser firefox --zip   # Firefox's, which the tests don't run
docs/extension.md describes the extension.
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import shutil
import sys
import unicodedata
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, Literal

ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from loupe_scan import html_report, invisible, phrases, report, stylesheets  # noqa: E402
from loupe_scan._version import __version__  # noqa: E402
from loupe_scan.render import (  # noqa: E402
    NEXT_BUDGET_MS,
    PAGE_TEXT_LIMIT,
    REST_BUDGET_MS,
    SUPERSEDED_BY_RENDERING,
    RenderSettings,
)
from loupe_scan.sarif import INFORMATION_URI, KIND_DESCRIPTIONS  # noqa: E402

# loupe_scan.scan by its full name: the package's own scan is the function.
scan = importlib.import_module("loupe_scan.scan")

SOURCE: Final[Path] = ROOT / "extension"
SHARED_SCRIPT: Final[Path] = ROOT / "src" / "loupe_scan" / "visibility.js"
# The files copied from extension/ as they are. manifest.json gets the version written into it.
STATIC_FILES: Final[tuple[str, ...]] = (
    "popup.html",
    "popup.css",
    "popup.js",
    "markup.js",
    "page.js",
    "report.js",
    "icons/icon-16.png",
    "icons/icon-32.png",
    "icons/icon-48.png",
    "icons/icon-128.png",
)
Browser = Literal["chrome", "firefox"]
# Firefox's own keys. Firefox wants an id for a Manifest V3 extension, and asks a new one to declare what data it
# collects: none. 140 is the first release that reads data_collection_permissions.
FIREFOX_SETTINGS: Final[dict[str, object]] = {
    "gecko": {
        "id": "loupe@devfrankduah.github.io",
        "strict_min_version": "140.0",
        "data_collection_permissions": {"required": ["none"]},
    }
}
# A fixed time for every entry, so the same sources always make the same zip.
ZIP_TIME: Final[tuple[int, int, int, int, int, int]] = (1980, 1, 1, 0, 0, 0)

# Python's \w, \W and \b are Unicode-aware; JavaScript's are ASCII-only even with the u flag, so they're spelled out.
_JS_WORD: Final[str] = r"[\p{L}\p{N}_]"
_JS_NOT_WORD: Final[str] = r"[^\p{L}\p{N}_]"
_JS_BOUNDARY: Final[str] = rf"(?:(?<!{_JS_WORD})(?={_JS_WORD})|(?<={_JS_WORD})(?!{_JS_WORD}))"


def _character_class(belongs: Callable[[str], bool]) -> str:
    """The inside of a JavaScript character class, for the u flag, holding exactly the characters belongs accepts."""
    ranges: list[tuple[int, int]] = []
    for code in range(0x110000):
        if belongs(chr(code)):
            if ranges and ranges[-1][1] == code - 1:
                ranges[-1] = (ranges[-1][0], code)
            else:
                ranges.append((code, code))
    return "".join(f"\\u{{{first:X}}}" + (f"-\\u{{{last:X}}}" if last > first else "") for first, last in ranges)


# Exactly what Python's \s and str.strip() treat as whitespace. JavaScript's own \s and trim() also take U+FEFF, which
# loupe counts as a zero-width character.
_JS_SPACE_CHARACTERS: Final[str] = _character_class(str.isspace)
_UNICODE_CLASSES: Final[dict[str, str]] = {
    "w": _JS_WORD,
    "W": _JS_NOT_WORD,
    "b": _JS_BOUNDARY,
    "s": f"[{_JS_SPACE_CHARACTERS}]",
    "S": f"[^{_JS_SPACE_CHARACTERS}]",
}
# Escapes whose meaning is the same in both languages under JavaScript's u flag, which refuses any other.
_SAME_ESCAPES: Final[frozenset[str]] = frozenset("nrt^$\\.*+?()[]{}|/")
_SAME_ESCAPES_IN_CLASS: Final[frozenset[str]] = _SAME_ESCAPES | {"-"}


def javascript_pattern(pattern: str) -> str:
    """A Python regular expression's source as JavaScript source for the u flag, or ValueError if it can't be sure."""
    pieces: list[str] = []
    in_class = False
    index = 0
    while index < len(pattern):
        character = pattern[index]
        if character == "\\":
            if index + 1 == len(pattern):
                raise ValueError("a pattern can't end in a backslash")
            escaped = pattern[index + 1]
            if escaped in _UNICODE_CLASSES and not in_class:
                pieces.append(_UNICODE_CLASSES[escaped])
            elif escaped in (_SAME_ESCAPES_IN_CLASS if in_class else _SAME_ESCAPES):
                pieces.append(character + escaped)
            else:
                raise ValueError(f"no JavaScript form for \\{escaped} here")
            index += 2
            continue
        if character == "[" and not in_class:
            in_class = True
        elif character == "]" and in_class:
            in_class = False
        elif not in_class and pattern.startswith(("(?P", "(?#", "(?i", "(?a", "(?L", "(?m", "(?s", "(?x"), index):
            raise ValueError("named groups, comments and inline flags aren't translated")
        code = ord(character)
        pieces.append(f"\\u{{{code:X}}}" if code < 0x20 or code > 0x7E else character)
        index += 1
    return "".join(pieces)


def _phrase_pattern(phrase: str) -> str:
    """The JavaScript source for phrase, matched as loupe_scan.phrases matches it."""
    if phrase == "you are":
        return javascript_pattern(phrases.YOU_ARE_FORMS.pattern)
    words = [
        "".join(c if c.isascii() and c.isalnum() else f"\\u{{{ord(c):X}}}" for c in word)
        for word in phrases.matching_form(phrase).split()
    ]
    joined = f"[{_JS_SPACE_CHARACTERS}]+".join(words)
    return joined if phrases.runs_words_together(phrase) else _JS_BOUNDARY + joined + _JS_BOUNDARY


def rules() -> dict[str, object]:
    """What the extension's scripts share with the Python package."""
    defaults = RenderSettings()
    return {
        "version": __version__,
        "whitespace": _JS_SPACE_CHARACTERS,
        "phrases": [[phrase, _phrase_pattern(phrase)] for phrase in phrases.INSTRUCTION_PHRASES],
        "spelled": [
            ["".join(phrases.matching_form(name).lower().split()), phrases.runs_words_together(name)]
            for name in phrases.INSTRUCTION_PHRASES
            if name != "you are"
        ],
        # Where a hyphen or the like joins two words, which phrases._words_parted puts a space for.
        "joint": javascript_pattern(phrases.JOINT.pattern),
        # The letters loupe_scan.phrases.matching_form reads as the Latin letters they imitate.
        "lookAlikes": phrases.LOOK_ALIKES,
        "lookAlike": "[" + "".join(f"\\u{{{ord(letter):X}}}" for letter in phrases.LOOK_ALIKES) + "]",
        # How loupe_scan.phrases.readings decodes text before matching, and its limits.
        "encoded": {
            "base64Run": javascript_pattern(phrases.BASE64_RUN.pattern),
            "numericReference": javascript_pattern(phrases.NUMERIC_REFERENCE.pattern),
            "percentRun": javascript_pattern(phrases.PERCENT_RUN.pattern),
            "runLimit": phrases.ENCODED_RUN_LIMIT,
            "decodedLimit": phrases.DECODED_LIMIT,
        },
        "kinds": {kind.name: kind.value for kind in scan.Kind},
        "kindDescriptions": {kind.value: short for kind, (short, _) in KIND_DESCRIPTIONS.items()},
        "kindTechniques": {kind.value: full for kind, (_, full) in KIND_DESCRIPTIONS.items()},
        "supersededByRendering": sorted(kind.value for kind in SUPERSEDED_BY_RENDERING),
        "labelAttributes": list(scan._LABEL_ATTRIBUTES),
        "metaKeyAttributes": list(scan._META_KEY_ATTRIBUTES),
        "fallbackContentTags": sorted(scan.FALLBACK_CONTENT_TAGS),
        # What a choice in a drop-down is reported past.
        "choices": {"mostWords": scan.MOST_WORDS_IN_A_CHOICE, "mostCharacters": scan.MOST_CHARACTERS_IN_A_CHOICE},
        "svgLabelTags": sorted(scan.SVG_LABEL_TAGS),
        "inShadowRoot": scan.IN_SHADOW_ROOT,
        "perRequestPlaceholder": scan.PER_REQUEST_PLACEHOLDER,
        "perRequestMetaName": javascript_pattern(scan._PER_REQUEST_META_NAME.pattern),
        # How loupe_scan.scan reads a JSON-LD block.
        "jsonLd": {
            "type": scan.JSON_LD_TYPE,
            "address": javascript_pattern(scan._JSON_LD_ADDRESS.pattern),
            "maxDepth": scan.MAX_JSON_LD_DEPTH,
        },
        # What loupe_scan.scan's generated-content check judges a ::before or ::after rule by, and its limits.
        "generated": {
            "hidingProperties": sorted(stylesheets.HIDING_PROPERTIES),
            "offsetProperties": list(stylesheets._OFFSET_PROPERTIES),
            "offscreenThresholdPx": stylesheets.OFFSCREEN_THRESHOLD_PX,
            "pxPerEm": stylesheets.PX_PER_EM,
            "length": javascript_pattern(stylesheets._LENGTH_PATTERN.pattern),
            "noOffset": sorted(stylesheets._NO_OFFSET),
            "forwardingPseudoClasses": sorted(stylesheets._FORWARDING_PSEUDO_CLASSES),
            "legacyPseudoElements": sorted(stylesheets._LEGACY_PSEUDO_ELEMENTS),
            "maxSelectorNesting": stylesheets._MAX_SELECTOR_NESTING,
            "maxHexEscapes": stylesheets._MAX_HEX_ESCAPES,
            "maxRuleNesting": stylesheets._MAX_RULE_NESTING,
            "maxNestedSelectorLength": stylesheets._MAX_NESTED_SELECTOR_LENGTH,
            "maxMatches": scan._MAX_GENERATED_MATCHES,
            "maxRules": scan._MAX_GENERATED_RULES,
            "maxLinkedStylesheets": stylesheets.MAX_LINKED_STYLESHEETS,
            "undrawnTags": sorted(scan._UNDRAWN_TAGS),
        },
        "invisible": {
            "tagCharacters": invisible.TAG_CHARACTERS,
            "variationSelectors": invisible.VARIATION_SELECTORS,
            "zeroWidth": invisible.ZERO_WIDTH,
            "bidiOverride": invisible.BIDI_OVERRIDE,
            "tagRun": javascript_pattern(invisible._TAG_RUN.pattern),
            "flagTags": javascript_pattern(invisible._FLAG_TAGS.pattern),
            "variationRun": javascript_pattern(invisible._VARIATION_RUN.pattern),
            "plainSelectorsCounted": invisible._PLAIN_SELECTORS_COUNTED,
            "zeroWidthRun": javascript_pattern(invisible._ZERO_WIDTH_RUN.pattern),
            "override": javascript_pattern(invisible._OVERRIDE.pattern),
        },
        # What the saved report shares with loupe_scan.html_report: its look, its policy and how it shows text.
        "report": {
            "style": html_report._STYLE,
            "contentSecurityPolicy": html_report.CONTENT_SECURITY_POLICY,
            "heldApartPaths": re.findall(r'<path d="([^"]+)"/>', html_report._HELD_APART),
            "informationUri": INFORMATION_URI,
            "overlayNote": html_report.OVERLAY_NOTE,
            # html_report.visible writes these as escapes: report.printable's characters first, then format characters.
            "unprintable": _character_class(lambda character: report._UNPRINTABLE.fullmatch(character) is not None),
            "format": _character_class(lambda character: unicodedata.category(character) == "Cf"),
        },
        # The steps and waits of a local rendered scan, from render.py's RenderSettings.
        "renderSettings": {
            "settleTimeoutMs": defaults.settle_timeout_ms,
            "scrollPauseMs": defaults.scroll_pause_ms,
            "growthTimeoutMs": defaults.growth_timeout_ms,
            "maxScrollSteps": defaults.max_scroll_steps,
            "nextBudgetMs": NEXT_BUDGET_MS,
            "restBudgetMs": REST_BUDGET_MS,
            "maxCentreSteps": defaults.max_centre_steps,
            "centreBudgetMs": defaults.centre_budget_ms,
            "maxOverlayChecks": defaults.max_overlay_checks,
            "overlayBudgetMs": defaults.overlay_budget_ms,
            "pageTextLimit": PAGE_TEXT_LIMIT,
            "pixelBudgetMs": defaults.pixel_budget_ms,
            "orderBudgetMs": defaults.order_budget_ms,
            "flashBudgetMs": defaults.flash_budget_ms,
        },
    }


def rules_script() -> str:
    text = json.dumps(rules(), indent=2, ensure_ascii=True, sort_keys=True)
    return (
        "// Written by scripts/build_extension.py from the loupe_scan package. Don't edit it: change the package.\n"
        f"globalThis.loupeRules = Object.freeze({text});\n"
    )


def manifest(test_host_permission: str | None, browser: Browser = "chrome") -> str:
    data = json.loads((SOURCE / "manifest.json").read_text(encoding="utf-8"))
    data["version"] = __version__
    if browser == "firefox":
        del data["minimum_chrome_version"]
        data["browser_specific_settings"] = FIREFOX_SETTINGS
    if test_host_permission is not None:
        # Only for tests: Playwright can't click the toolbar button that grants activeTab.
        data["host_permissions"] = [test_host_permission]
    return json.dumps(data, indent=2) + "\n"


def build(out: Path, *, test_host_permission: str | None = None, browser: Browser = "chrome") -> list[str]:
    """Write the unpacked extension into out, emptied first, and return its files' names in order."""
    if out.exists():
        shutil.rmtree(out)
    (out / "icons").mkdir(parents=True)
    names: list[str] = []
    for name in STATIC_FILES:
        shutil.copyfile(SOURCE / name, out / name)
        names.append(name)
    shutil.copyfile(SHARED_SCRIPT, out / "visibility.js")
    (out / "rules.js").write_text(rules_script(), encoding="utf-8")
    (out / "manifest.json").write_text(manifest(test_host_permission, browser), encoding="utf-8")
    return sorted([*names, "visibility.js", "rules.js", "manifest.json"])


def write_zip(built: Path, names: Sequence[str], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            entry = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            entry.external_attr = 0o644 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, (built / name).read_bytes())


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build loupe's browser extension.")
    parser.add_argument("--browser", choices=["chrome", "firefox"], default="chrome", help="untested in Firefox")
    parser.add_argument("--out", type=Path, help="where to write it unpacked: build/extension, or extension-firefox")
    parser.add_argument("--zip", action="store_true", help="also write the zip a store listing takes, in dist/")
    parser.add_argument("--test-host-permission", metavar="PATTERN", help=argparse.SUPPRESS)
    options = parser.parse_args(arguments)
    if options.zip and options.test_host_permission is not None:
        parser.error("a zip is never built with a test host permission")
    suffix = "" if options.browser == "chrome" else f"-{options.browser}"
    out = options.out if options.out is not None else ROOT / "build" / f"extension{suffix}"
    names = build(out, test_host_permission=options.test_host_permission, browser=options.browser)
    print(f"built {out}")
    if options.zip:
        destination = ROOT / "dist" / f"loupe-extension{suffix}-{__version__}.zip"
        write_zip(out, names, destination)
        print(f"wrote {destination} ({destination.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
