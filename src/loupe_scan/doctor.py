"""loupe doctor: whether this machine has what loupe needs, in plain words, and what to do about anything it lacks.

It checks the Python version, Chromium for rendered scans and whether its
sandbox starts, how much memory a rendered page may use here, the mcp extra,
and which Bright Data credentials are set. It never shows a credential's
value and makes no network request, so it can't say whether a credential
works, only whether loupe will use it. It starts Chromium on no page and
closes it again at once. It exits with 1 when something loupe would use is
set up but won't work, and with 0 otherwise, a missing extra included.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

from loupe_scan._version import __version__
from loupe_scan.errors import SetupError
from loupe_scan.fetch import TOKEN_ENVIRONMENT_VARIABLE
from loupe_scan.render import (
    BROWSER_ENDPOINT_VARIABLE,
    CHROMIUM_INSTALL_HINT,
    PLAYWRIGHT_INSTALL_HINT,
    RENDER_DEADLINE_SECONDS,
    RENDER_MEMORY_LIMIT_MB,
    LocalChromium,
    probe_local_chromium,
    process_tree_memory,
    read_browser_endpoint,
)
from loupe_scan.report import printable

EXIT_OK: Final[int] = 0
EXIT_PROBLEM: Final[int] = 1
_MB: Final[int] = 1024 * 1024
# Where Linux keeps a container's memory limit: cgroup v2's file, then v1's.
CGROUP_MEMORY_LIMITS: Final[tuple[Path, ...]] = (
    Path("/sys/fs/cgroup/memory.max"),
    Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
)
HEADER: Final[str] = (
    "loupe doctor checks what loupe needs on this machine. It shows no credential's value and makes no network request."
)


class Status(str, Enum):
    OK = "ok"
    # Something optional isn't installed.
    MISSING = "missing"
    # It works, with a catch worth knowing.
    WARNING = "warning"
    # Something loupe would use is set up but won't work.
    PROBLEM = "problem"


@dataclass(frozen=True)
class Check:
    status: Status
    summary: str
    # What to do about it, or None when there's nothing to do.
    next_step: str | None = None


def versions_check(version: Sequence[int]) -> Check:
    return Check(Status.OK, f"Python {'.'.join(str(part) for part in version[:3])}, loupe {__version__}")


def chromium_check(state: LocalChromium, why: str | None) -> Check:
    """What probe_local_chromium's answer means for rendered scans. why is loupe's own words for what stopped
    Chromium, which a problem repeats."""
    if state is LocalChromium.SANDBOXED:
        return Check(Status.OK, "Chromium starts, with its sandbox, for rendered scans")
    if state is LocalChromium.UNSANDBOXED:
        return Check(
            Status.WARNING,
            "Chromium starts only without its sandbox, so a page that exploited a bug in Chromium could reach what "
            "your account can",
            "Run loupe as an ordinary user rather than root, on a system that lets Chromium make user namespaces, or "
            "in loupe's Docker image as docs/docker.md describes. docs/threat-model.md says what's at stake.",
        )
    if state is LocalChromium.NO_PLAYWRIGHT:
        return Check(
            Status.MISSING,
            "Chromium for rendered scans: the render extra isn't installed, so loupe reads the markup alone",
            f"To render pages, as --render, loupe mcp's auto mode and loupe bench do, {PLAYWRIGHT_INSTALL_HINT}",
        )
    if state is LocalChromium.NOT_INSTALLED:
        return Check(
            Status.MISSING,
            "Chromium for rendered scans: Playwright is installed, but its Chromium isn't",
            f"To render pages, run {CHROMIUM_INSTALL_HINT}",
        )
    return Check(
        Status.PROBLEM,
        f"Chromium is installed but won't start: {why or 'loupe was given no reason'}",
        "Run playwright install --with-deps chromium, which on Linux also installs the libraries Chromium needs",
    )


def memory_check(*, readable: bool, available_mb: int | None, limit_mb: int = RENDER_MEMORY_LIMIT_MB) -> Check:
    """How much memory a rendered page may use here: readable says whether loupe can read what a browser holds, and
    available_mb is what this machine, or its container, has, or None when that can't be read."""
    if not readable:
        return Check(
            Status.WARNING,
            f"loupe can't read how much memory Chromium uses here, so only the {RENDER_DEADLINE_SECONDS:.0f} s "
            "deadline stops a rendered page that runs away with it",
            "For the memory limit as well, run loupe on Linux or macOS, or in its Docker image as docs/docker.md "
            "describes",
        )
    if available_mb is not None and available_mb < limit_mb:
        return Check(
            Status.WARNING,
            f"This machine has {available_mb:,} MB, less than the {limit_mb:,} MB a rendered page may use before "
            "loupe stops it, so a heavy page could run it out of memory first",
            f"Give the machine or container at least {limit_mb:,} MB, or scan without --render, or start loupe mcp "
            "with --scan markup",
        )
    has = "" if available_mb is None else f", and this machine has {available_mb:,} MB"
    return Check(Status.OK, f"Memory: loupe stops a rendered page whose browser holds more than {limit_mb:,} MB{has}")


def mcp_check(installed: bool) -> Check:
    if installed:
        return Check(Status.OK, "The mcp extra, for loupe mcp and loupe bench")
    return Check(
        Status.MISSING,
        "The mcp extra isn't installed, so loupe mcp and loupe bench can't run",
        "To serve loupe to an agent, or measure one with loupe bench, run pip install 'loupe-scan[mcp]'",
    )


def credentials_check(environment: Mapping[str, str]) -> Check:
    """Which Bright Data credentials are set, and so where loupe gets pages from. No value is shown."""
    token = bool(environment.get(TOKEN_ENVIRONMENT_VARIABLE, "").strip())
    try:
        endpoint = read_browser_endpoint(environment) is not None
    except SetupError as error:
        # loupe's own words, which leave the value out.
        return Check(
            Status.PROBLEM,
            str(error),
            f"Set {BROWSER_ENDPOINT_VARIABLE} to the Browser API's wss:// address, or unset it to render in local "
            "Chromium",
        )
    if endpoint and not token:
        return Check(
            Status.PROBLEM,
            f"{BROWSER_ENDPOINT_VARIABLE} is set and {TOKEN_ENVIRONMENT_VARIABLE} isn't, so loupe uses Bright Data, "
            "and a scan without --render, which fetches the page through Web Unlocker, stops for want of the token",
            f"Set {TOKEN_ENVIRONMENT_VARIABLE} as well, or pass --backend local to fetch pages from this machine",
        )
    if endpoint:
        return Check(
            Status.OK,
            f"Bright Data: {TOKEN_ENVIRONMENT_VARIABLE} and {BROWSER_ENDPOINT_VARIABLE} are set, so pages come "
            "through Web Unlocker, and loupe URL --render renders them in the Browser API",
        )
    if token:
        return Check(
            Status.OK,
            f"Bright Data: {TOKEN_ENVIRONMENT_VARIABLE} is set, so pages come through Web Unlocker, and rendered "
            "scans run in local Chromium",
        )
    return Check(Status.OK, "Pages come from this machine, as no Bright Data credential is set")


def physical_memory_mb() -> int | None:
    """This machine's memory, or None where it can't be read, as on Windows."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // _MB
    except (AttributeError, ValueError, OSError):
        return None


def container_memory_mb(paths: Sequence[Path] = CGROUP_MEMORY_LIMITS) -> int | None:
    """The memory limit of the Linux container loupe runs in, from the first of paths there is, or None for none."""
    for path in paths:
        try:
            text = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            continue
        # cgroup v2 writes "max" for no limit, and v1 a number too large for any machine, which min() passes over.
        return int(text) // _MB if text.isdigit() else None
    return None


def run_checks(environment: Mapping[str, str]) -> list[Check]:
    known = [found for found in (physical_memory_mb(), container_memory_mb()) if found is not None]
    return [
        versions_check(sys.version_info[:3]),
        chromium_check(*probe_local_chromium()),
        memory_check(readable=process_tree_memory(os.getpid()) is not None, available_mb=min(known, default=None)),
        mcp_check(importlib.util.find_spec("mcp") is not None),
        credentials_check(environment),
    ]


def report_lines(checks: Sequence[Check]) -> list[str]:
    """The checks as loupe doctor prints them: a line each, then what to do next."""
    width = max(len(status.value) for status in Status)
    lines = [f"{check.status.value:<{width}}  {check.summary}" for check in checks]
    steps = [check.next_step for check in checks if check.next_step is not None]
    lines.append("")
    if steps:
        lines += ["What to do next:", *(f"- {step}" for step in steps)]
    else:
        lines.append("Nothing to do: loupe has everything it needs here.")
    return lines


def doctor_main(argv: Sequence[str], *, environment: Mapping[str, str] = os.environ) -> int:
    argparse.ArgumentParser(
        prog="loupe doctor",
        description="Check what loupe needs on this machine and say what to do about anything missing. It shows no "
        "credential's value, makes no network request, and starts Chromium on no page for a moment.",
    ).parse_args(argv)
    print(HEADER, end="\n\n", flush=True)
    checks = run_checks(environment)
    for line in report_lines(checks):
        print(printable(line))
    return EXIT_PROBLEM if any(check.status is Status.PROBLEM for check in checks) else EXIT_OK
