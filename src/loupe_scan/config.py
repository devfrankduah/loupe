"""loupe's settings file: [tool.loupe] in pyproject.toml, or loupe.toml, in the folder loupe runs from.

docs/config.md describes the keys. Flags on the command line win over the file.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from loupe_scan.report import FailOn, OverlayAction, PageReport
from loupe_scan.scan import Finding, Kind, normalize_whitespace
from loupe_scan.strip import StripPolicy

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - only Python 3.10 runs this branch
    import tomli as tomllib

LOUPE_TOML: Final[str] = "loupe.toml"
PYPROJECT_TOML: Final[str] = "pyproject.toml"
# The file's values for loupe's two scans, as the command line names them.
SCAN_MODES: Final[dict[str, bool]] = {"markup": False, "render": True}
_KEYS: Final[tuple[str, ...]] = ("scan", "fail-on", "allow-private-addresses", "ignore", "strip", "overlay-action")
_RULE_KEYS: Final[tuple[str, ...]] = ("kind", "tag", "url", "text", "reason")


class ConfigError(ValueError):
    """The settings file couldn't be read, or holds a key or value loupe doesn't take. The message says where."""


@dataclass(frozen=True)
class IgnoreRule:
    """Findings to leave out of the results: those matching every field the rule gives."""

    kind: Kind | None = None
    # The element's tag name, in lower case.
    tag: str | None = None
    # A shell-style pattern the page's URL must match, such as https://example.com/blog/*.
    url: str | None = None
    # Text the finding must contain, compared without regard to case or runs of whitespace.
    text: str | None = None

    def matches(self, finding: Finding, page_url: str) -> bool:
        if self.kind is not None and finding.kind is not self.kind:
            return False
        if self.tag is not None and finding.tag.lower() != self.tag:
            return False
        if self.url is not None and not fnmatch.fnmatchcase(page_url, self.url):
            return False
        return self.text is None or self.text in normalize_whitespace(finding.text).casefold()


@dataclass(frozen=True)
class Config:
    """What the settings file sets. None means it leaves that setting to the command line's default."""

    path: Path | None = None
    render: bool | None = None
    fail_on: FailOn | None = None
    allow_private_addresses: bool | None = None
    ignore: tuple[IgnoreRule, ...] = ()
    # Which hidden text loupe mcp's strip and block modes take out, when it's started with --config.
    strip: StripPolicy | None = None
    # What loupe and loupe mcp do with text an overlay always covers that's worded like an instruction to an AI.
    overlay_action: OverlayAction | None = None


def find_config(directory: Path) -> tuple[Path, Mapping[str, object]] | None:
    """The settings file in directory and loupe's table from it, or None when there's none.

    loupe.toml wins over [tool.loupe] in pyproject.toml. Raises ConfigError for a file that isn't valid TOML.
    """
    loupe_toml = directory / LOUPE_TOML
    if loupe_toml.is_file():
        return loupe_toml, _read_toml(loupe_toml)
    pyproject = directory / PYPROJECT_TOML
    if pyproject.is_file():
        table = _tool_table(_read_toml(pyproject), pyproject)
        if table is not None:
            return pyproject, table
    return None


def load_config(explicit: Path | None, directory: Path) -> Config:
    """The settings from explicit, a file named with --config, or else from the settings file in directory.

    Raises ConfigError, saying which file and key, for a file that can't be read or a value loupe doesn't take.
    """
    if explicit is None:
        found = find_config(directory)
        if found is None:
            return Config()
        path, table = found
    else:
        path = explicit
        document = _read_toml(path)
        if path.name == PYPROJECT_TOML:
            tool = _tool_table(document, path)
            if tool is None:
                raise ConfigError(f"{path} has no [tool.loupe] table")
            table = tool
        else:
            table = document
    return parse_config(table, path)


def parse_config(table: Mapping[str, object], path: Path) -> Config:
    """The settings in loupe's table from the file at path. Raises ConfigError for a key or value it doesn't take."""
    unknown = [key for key in table if key not in _KEYS]
    if unknown:
        raise ConfigError(f"{path}: unknown key {unknown[0]!r}; loupe takes {_listed(_KEYS)}")
    scan = _optional_choice(table, "scan", tuple(SCAN_MODES), path)
    fail_on = _optional_choice(table, "fail-on", tuple(item.value for item in FailOn), path)
    strip = _optional_choice(table, "strip", tuple(item.value for item in StripPolicy), path)
    overlay_action = _optional_choice(table, "overlay-action", tuple(item.value for item in OverlayAction), path)
    allow_private = table.get("allow-private-addresses")
    if allow_private is not None and not isinstance(allow_private, bool):
        raise ConfigError(f"{path}: allow-private-addresses must be true or false")
    rules = table.get("ignore", [])
    if not isinstance(rules, list):
        raise ConfigError(f"{path}: ignore must be an array of tables, written [[tool.loupe.ignore]] or [[ignore]]")
    return Config(
        path=path,
        render=None if scan is None else SCAN_MODES[scan],
        fail_on=None if fail_on is None else FailOn(fail_on),
        allow_private_addresses=allow_private,
        ignore=tuple(_ignore_rule(rule, number, path) for number, rule in enumerate(rules, 1)),
        strip=None if strip is None else StripPolicy(strip),
        overlay_action=None if overlay_action is None else OverlayAction(overlay_action),
    )


def apply_ignore_rules(page: PageReport, rules: Sequence[IgnoreRule]) -> PageReport:
    """page without the findings any of rules match, counting them in ignored_findings."""
    if not rules:
        return page
    kept = [item for item in page.findings if not any(rule.matches(item.finding, page.url) for rule in rules)]
    return dataclasses.replace(page, findings=kept, ignored_findings=len(page.findings) - len(kept))


def _read_toml(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except OSError as error:
        raise ConfigError(f"could not read {path}: {error.strerror or error}") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} isn't valid TOML: {error}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path} isn't valid TOML: TOML is UTF-8, and this file isn't") from None
    except RecursionError:
        raise ConfigError(f"{path} isn't a settings file loupe reads: its arrays or tables nest too deeply") from None


def _tool_table(document: Mapping[str, object], path: Path) -> Mapping[str, object] | None:
    tool = document.get("tool")
    if not isinstance(tool, dict):
        return None
    table = tool.get("loupe")
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: tool.loupe must be a table, written [tool.loupe]")
    return table


def _listed(words: Sequence[str]) -> str:
    quoted = [repr(word) for word in words]
    return ", ".join(quoted[:-1]) + " and " + quoted[-1] if len(quoted) > 1 else quoted[0]


def _alternatives(words: Sequence[str]) -> str:
    quoted = [repr(word) for word in words]
    return ", ".join(quoted[:-1]) + " or " + quoted[-1] if len(quoted) > 1 else quoted[0]


def _optional_choice(table: Mapping[str, object], key: str, choices: tuple[str, ...], path: Path) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or value not in choices:
        raise ConfigError(f"{path}: {key} must be {_alternatives(choices)}")
    return value


def _ignore_rule(rule: object, number: int, path: Path) -> IgnoreRule:
    where = f"{path}: ignore rule {number}"
    if not isinstance(rule, dict):
        raise ConfigError(f"{where} must be a table")
    unknown = [key for key in rule if key not in _RULE_KEYS]
    if unknown:
        raise ConfigError(f"{where}: unknown key {unknown[0]!r}; a rule takes {_listed(_RULE_KEYS)}")
    values: dict[str, str] = {}
    for key in _RULE_KEYS:
        value = rule.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where}: {key} must be a string with something in it")
        values[key] = value
    if not values.keys() - {"reason"}:
        raise ConfigError(f"{where} matches every finding; give it a kind, tag, url or text")
    kind = values.get("kind")
    if kind is not None and kind not in {item.value for item in Kind}:
        raise ConfigError(f"{where}: kind must be one of {_alternatives([item.value for item in Kind])}")
    text = values.get("text")
    return IgnoreRule(
        kind=None if kind is None else Kind(kind),
        tag=None if "tag" not in values else values["tag"].strip().lower(),
        url=values.get("url"),
        text=None if text is None else normalize_whitespace(text).casefold(),
    )
