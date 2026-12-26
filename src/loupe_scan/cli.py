"""Command line entry points: loupe <url> [<url> ...] [--render] and loupe report <results.json>... -o <page.html>"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

from loupe_scan.page_encoding import decode_saved_page
from loupe_scan._version import __version__
from loupe_scan.audit import log_main
from loupe_scan.backend import Backend
from loupe_scan.bench import bench_main
from loupe_scan.doctor import doctor_main
from loupe_scan.baseline import Baseline, BaselineError, apply_baseline, baseline_note, load_baseline, write_baseline
from loupe_scan.config import Config, ConfigError, apply_ignore_rules, load_config
from loupe_scan.errors import PageFetchError, SetupError
from loupe_scan.fetch import DEFAULT_UNLOCKER_ZONE, TOKEN_ENVIRONMENT_VARIABLE
from loupe_scan.output_files import write_text_file
from loupe_scan.render import BROWSER_ENDPOINT_VARIABLE, open_renderer
from loupe_scan.html_report import render_html_report
from loupe_scan.sarif import sarif_log
from loupe_scan.sitemap import DEFAULT_SITEMAP_LIMIT, SitemapError, SitemapPages
from loupe_scan.report import (
    DEFAULT_QUOTE_CHARACTERS,
    FailOn,
    OverlayAction,
    PageReport,
    findings_counted,
    page_to_dict,
    printable,
    render_text,
    summary_markdown,
    summary_table,
)
from loupe_scan.session import ScanSession, ScanSettings, output_redactor, scan_supplied_html, scrub_strings
from loupe_scan.site import PageRecord, ReportFormatError, load_results, render_report_page, run_date_from_filename
from loupe_scan.urls import redact_url, redact_urls, url_problem


# Every page was scanned in full and none had a finding --fail-on counts.
EXIT_OK = 0
# Every page was scanned in full and at least one had a finding --fail-on counts.
EXIT_FINDINGS = 1
# A page couldn't be scanned in full (blocked, stopped by robots.txt, not
# fetched or loaded, or its markdown not compared), or loupe couldn't run.
# It wins over EXIT_FINDINGS, since the results are incomplete.
EXIT_ERROR = 2
EXIT_USAGE = EXIT_ERROR
OUTPUT_FORMATS = ("text", "json", "sarif")


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return number


def _positive_int(value: str) -> int:
    number = _non_negative_int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _build_parser(config: Config = Config(), *, recording: bool = False) -> argparse.ArgumentParser:
    """The options for loupe's scans, or with recording, for loupe baseline, which scans pages and writes a baseline."""
    parser = argparse.ArgumentParser(
        prog="loupe baseline" if recording else "loupe",
        description=(
            "Scan pages and record their findings, as fingerprints, in a baseline file for --baseline."
            if recording
            else "Flag text that readers can't see but an AI agent reading the page would."
        ),
        # Raw, so the report command stays on one line however wide the terminal is.
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "To turn results files written with --json-output into one HTML page:\n"
            "  loupe report RESULTS [RESULTS ...] -o PATH\n"
            "To record the findings now, so --baseline counts only new ones later:\n"
            "  loupe baseline URL [URL ...] -o loupe-baseline.json\n"
            "To serve loupe's tools to an agent over MCP (needs the mcp extra):\n"
            "  loupe mcp\n"
            "To add up the audit log loupe mcp --audit-log writes, or export it as CSV or JSON:\n"
            "  loupe log summary LOG\n"
            "  loupe log export LOG [--format json]\n"
            "To measure how often an agent follows instructions hidden in loupe's canary pages (needs the mcp and "
            "render extras, and Chromium):\n"
            "  loupe bench --agent MODULE:FACTORY\n"
            "To check what loupe needs on this machine, and what to do about anything missing:\n"
            "  loupe doctor\n"
            "See loupe report --help, loupe baseline --help, loupe mcp --help, loupe log --help and loupe bench --help."
        ),
    )
    parser.add_argument("urls", nargs="*", metavar="url", help="page to fetch and scan")
    parser.add_argument(
        "--urls-file",
        metavar="PATH",
        help=(
            "also scan the URLs in PATH, one per line, after any given above; blank lines and lines "
            "starting with # are skipped, and - reads standard input"
        ),
    )
    parser.add_argument(
        "--sitemap",
        metavar="URL",
        help=(
            "also scan the pages the sitemap at URL lists on its own host, after any given above, one request at a "
            "time and as robots.txt and its Crawl-delay allow. A sitemap index is followed one level down"
        ),
    )
    parser.add_argument(
        "--sitemap-limit",
        type=_positive_int,
        default=DEFAULT_SITEMAP_LIMIT,
        metavar="N",
        help=f"scan at most N pages from the sitemap (default: {DEFAULT_SITEMAP_LIMIT})",
    )
    parser.add_argument(
        "--html-file",
        metavar="PATH",
        help=(
            "scan the HTML saved in PATH as the page at the one URL given, without fetching it; - reads "
            "standard input. With --render, local Chromium is given the HTML as the page at that URL"
        ),
    )
    parser.add_argument(
        "--backend",
        type=Backend,
        choices=list(Backend),
        metavar="{local,brightdata}",
        help=(
            "where pages are loaded from: local (this machine, no account needed) or brightdata "
            f"(Bright Data's APIs). Default: brightdata when {TOKEN_ENVIRONMENT_VARIABLE} or "
            f"{BROWSER_ENDPOINT_VARIABLE} is set, local otherwise"
        ),
    )
    parser.add_argument(
        "--zone",
        default=DEFAULT_UNLOCKER_ZONE,
        help=f"Bright Data Web Unlocker zone for HTML (default: {DEFAULT_UNLOCKER_ZONE})",
    )
    parser.add_argument(
        "--skip-markdown", action="store_true", help="scan the HTML only and skip the markdown comparison"
    )
    parser.add_argument(
        "--render",
        action=argparse.BooleanOptionalAction,
        default=bool(config.render),
        help=(
            "load each page in Chromium and check what actually shows, scrolling to the bottom; the "
            f"brightdata backend uses the Browser API endpoint in {BROWSER_ENDPOINT_VARIABLE} if it's set, "
            "and local Chromium otherwise. --no-render reads the markup only, whatever the settings file says"
        ),
    )
    parser.add_argument(
        "--ignore-robots",
        action="store_true",
        help=(
            "fetch pages even where robots.txt asks loupe not to, for pages you own or have permission "
            "to scan (local backend only)"
        ),
    )
    parser.add_argument(
        "--allow-private-addresses",
        action=argparse.BooleanOptionalAction,
        default=bool(config.allow_private_addresses),
        help=(
            "let the local backend and local Chromium fetch private, loopback and other non-public addresses, "
            "such as this machine or its network. Only for pages you trust, such as your own site served locally. "
            "--no-allow-private-addresses refuses them, whatever the settings file says"
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        metavar="PATH",
        help=(
            f"read settings from PATH instead of {_settings_files()} in the current folder; "
            "flags given here win over the file. docs/config.md lists the settings"
        ),
    )
    if recording:
        parser.add_argument(
            "-o", "--output", type=Path, required=True, metavar="PATH", help="the baseline file to write"
        )
    else:
        parser.add_argument(
            "--format",
            choices=OUTPUT_FORMATS,
            default="text",
            help=(
                "print the results as text (the default), as a JSON array in the format docs/json.md describes, "
                "or as SARIF 2.1.0, as docs/sarif.md describes"
            ),
        )
        parser.add_argument(
            "--json",
            dest="format",
            action="store_const",
            const="json",
            help="the same as --format json",
        )
        parser.add_argument(
            "--json-output",
            type=Path,
            metavar="PATH",
            help="also write the results as JSON to PATH, in the same format",
        )
        parser.add_argument(
            "--sarif-output",
            type=Path,
            metavar="PATH",
            help="also write the results as SARIF 2.1.0 to PATH, for GitHub code scanning and the like",
        )
        parser.add_argument(
            "--html-output",
            type=Path,
            metavar="PATH",
            help=(
                "also write the results to PATH as one HTML page, with each page's verdict and every finding; "
                "text from the pages is shown escaped, as plain text, and marked untrusted"
            ),
        )
        parser.add_argument(
            "--markdown-summary",
            type=Path,
            metavar="PATH",
            help=(
                "also add the summary table and exit code to PATH as Markdown, appending to what's there, "
                "such as a CI job summary"
            ),
        )
        parser.add_argument(
            "--quote-chars",
            type=_non_negative_int,
            default=DEFAULT_QUOTE_CHARACTERS,
            metavar="N",
            help=f"cut quoted hidden text to N characters, 0 for no limit (default: {DEFAULT_QUOTE_CHARACTERS})",
        )
        parser.add_argument(
            "--fail-on",
            type=FailOn,
            choices=list(FailOn),
            default=FailOn.INSTRUCTIONS if config.fail_on is None else config.fail_on,
            metavar="{instructions,hidden,never}",
            help=(
                "which findings make loupe exit 1: instructions (hidden text worded like an instruction to an AI), "
                "hidden (any hidden text) or never (default: instructions, unless the settings file says otherwise). "
                "A page that couldn't be scanned always exits 2"
            ),
        )
        parser.add_argument(
            "--overlay-action",
            type=OverlayAction,
            choices=list(OverlayAction),
            default=OverlayAction.FLAG if config.overlay_action is None else config.overlay_action,
            metavar="{flag,strip,block}",
            help=(
                "what to do with text an overlay such as a cookie wall always covers, when it's worded like an "
                "instruction to an AI: flag reports it and leaves it out of the exit code, as a reader may close the "
                "overlay; strip and block, which loupe mcp uses to take it out or withhold the page, also count it "
                "for --fail-on instructions and hidden (default: flag, unless the settings file says otherwise)"
            ),
        )
        parser.add_argument(
            "--baseline",
            type=Path,
            metavar="PATH",
            help=(
                "count only findings the baseline in PATH, written by loupe baseline, doesn't already hold, in the "
                "verdict and the exit code"
            ),
        )
    parser.add_argument("--version", action="version", version=f"loupe {__version__}")
    return parser


def _settings_files() -> str:
    return "loupe.toml or [tool.loupe] in pyproject.toml"


def _load_config(raw_arguments: Sequence[str]) -> Config | None:
    """The settings for this run, from --config or the current folder, or None after saying why they can't be read."""
    finder = argparse.ArgumentParser(add_help=False)
    finder.add_argument("--config", type=Path)
    known, _ = finder.parse_known_args(raw_arguments)
    try:
        # Relative, so a file found here is named as the user would name it.
        config = load_config(known.config, Path())
    except ConfigError as error:
        _note(str(error))
        return None
    if config.path is not None:
        _note(f"using settings from {config.path}")
    return config


def _build_report_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="loupe report",
        description=(
            "Turn results JSON files into one self-contained HTML page. Give a markup-only run and a "
            "--render run of the same pages to see them side by side."
        ),
    )
    parser.add_argument("results", type=Path, nargs="+", help="JSON written by loupe --json or --json-output")
    parser.add_argument("-o", "--output", type=Path, required=True, metavar="PATH", help="HTML file to write")
    return parser


def report_main(argv: Sequence[str]) -> int:
    arguments = _build_report_parser().parse_args(argv)
    pages: list[PageRecord] = []
    for results_path in arguments.results:
        try:
            pages.extend(load_results(results_path.read_text(encoding="utf-8")))
        except OSError as error:
            print(f"loupe report: could not read {results_path}: {error.strerror}", file=sys.stderr)
            return EXIT_USAGE
        except UnicodeDecodeError:
            print(f"loupe report: could not read {results_path}: it isn't UTF-8 text", file=sys.stderr)
            return EXIT_USAGE
        except ReportFormatError as error:
            print(f"loupe report: {results_path}: {error}", file=sys.stderr)
            return EXIT_USAGE

    run_dates = [date for date in map(run_date_from_filename, arguments.results) if date is not None]
    page_html = render_report_page(tuple(pages), max(run_dates, default=None))
    try:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        write_text_file(arguments.output, page_html)
    except OSError as error:
        print(f"loupe report: could not write {arguments.output}: {error.strerror}", file=sys.stderr)
        return EXIT_USAGE
    print(f"wrote {arguments.output}")
    return EXIT_OK


def _note(message: str) -> None:
    print(f"loupe: {redact_urls(message)}", file=sys.stderr, flush=True)


def _read_urls_file(name: str) -> list[str]:
    """The URLs listed in the file called name, or on standard input for -. Raises OSError or UnicodeDecodeError."""
    if name == "-":
        text = sys.stdin.read()
    else:
        # utf-8-sig, so a file saved with a byte order mark reads the same as one without.
        text = Path(name).read_text(encoding="utf-8-sig")
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def _urls_to_scan(arguments: argparse.Namespace) -> list[str] | None:
    """Every URL to scan, each once, in the order given, or None after explaining why there are none."""
    urls: list[str] = list(arguments.urls)
    if arguments.urls_file is not None:
        try:
            urls.extend(_read_urls_file(arguments.urls_file))
        except OSError as error:
            _note(f"could not read {arguments.urls_file}: {error.strerror or error}")
            return None
        except UnicodeDecodeError:
            _note(f"could not read {arguments.urls_file}: it isn't UTF-8 text")
            return None
    if not urls and arguments.sitemap is None:
        _note("give at least one URL to scan, a file of them with --urls-file, or a sitemap with --sitemap")
        return None
    unique = list(dict.fromkeys(urls))
    if len(unique) < len(urls):
        repeats = len(urls) - len(unique)
        _note(f"scanning each URL once: {repeats:,} {'repeat was' if repeats == 1 else 'repeats were'} left out")
    return unique


def _html_file_url(arguments: argparse.Namespace) -> list[str] | None:
    """The one URL a saved HTML file is scanned as, or None after explaining why the arguments don't give one."""
    if arguments.urls_file is not None or arguments.sitemap is not None or len(arguments.urls) != 1:
        _note("--html-file scans one page: give the one URL its HTML came from, and no --urls-file or --sitemap")
        return None
    (url,) = arguments.urls
    problem = url_problem(url)
    if problem is not None:
        _note(f"--html-file needs the http(s) URL its HTML came from, and {problem}")
        return None
    for given, option in ((arguments.backend is not None, "--backend"), (arguments.ignore_robots, "--ignore-robots")):
        if given:
            _note(f"{option} has no effect with --html-file, which fetches nothing")
    return [url]


def _read_html_file(name: str) -> str | None:
    """The HTML in the file called name, or on standard input for -, or None after explaining why it can't be read."""
    try:
        body = sys.stdin.buffer.read() if name == "-" else Path(name).read_bytes()
    except OSError as error:
        _note(f"could not read {name}: {error.strerror or error}")
        return None
    # A saved page has no Content-Type header, so its charset comes from a byte order mark or the page itself.
    return decode_saved_page(body)


def _scan_html_file(html: str, url: str, arguments: argparse.Namespace) -> PageReport:
    markdown = not arguments.skip_markdown
    if not arguments.render:
        return scan_supplied_html(html, url, backend=Backend.LOCAL, markdown=markdown)
    with open_renderer(None, public_only=not arguments.allow_private_addresses, use_environment_proxy=True) as renderer:
        return scan_supplied_html(html, url, backend=Backend.LOCAL, markdown=markdown, renderer=renderer)


MCP_INSTALL_HINT = "run pip install 'loupe-scan[mcp]'"


def mcp_main(argv: Sequence[str]) -> int:
    """loupe mcp, which needs the MCP SDK from the mcp extra."""
    if importlib.util.find_spec("mcp") is None:
        _note(f"loupe mcp needs the MCP Python SDK: {MCP_INSTALL_HINT}")
        return EXIT_USAGE
    from loupe_scan.mcp_server import main as serve

    return serve(argv)


def bench_command(argv: Sequence[str]) -> int:
    """loupe bench, whose loupe condition is loupe mcp's fetch_page, from the mcp extra. It renders pages too, and says
    so when Playwright or Chromium is missing."""
    if importlib.util.find_spec("mcp") is None:
        _note(
            f"loupe bench needs the MCP Python SDK, as its loupe condition is loupe mcp's fetch_page: {MCP_INSTALL_HINT}"
        )
        return EXIT_USAGE
    return bench_main(argv)


# The files a scan reads, then the ones it writes, by option.
_READ_OPTIONS: Final[tuple[tuple[str, str], ...]] = (
    ("--html-file", "html_file"),
    ("--urls-file", "urls_file"),
    ("--baseline", "baseline"),
)
_WRITE_OPTIONS: Final[tuple[tuple[str, str], ...]] = (
    ("--json-output", "json_output"),
    ("--sarif-output", "sarif_output"),
    ("--html-output", "html_output"),
    ("--markdown-summary", "markdown_summary"),
    ("--output", "output"),
)


def _same_file(arguments: argparse.Namespace) -> str | None:
    """Why an output names a file another option names too, or None when none does: writing it would replace the
    other output, or the file the scan reads. Two options that only read may share a file. A device such as
    /dev/null takes any number of writes, so it's left out."""
    named: dict[object, str] = {}
    for option, attribute in (*_READ_OPTIONS, *_WRITE_OPTIONS):
        value = getattr(arguments, attribute, None)
        if value is None or str(value) == "-":
            continue
        path = Path(value)
        key: object
        try:
            status = path.stat()
        except OSError:
            key = path.resolve()
        else:
            if not stat.S_ISREG(status.st_mode):
                continue
            key = (status.st_dev, status.st_ino)
        if key in named and (option, attribute) in _WRITE_OPTIONS:
            return f"{named[key]} and {option} name the same file, and writing one would replace the other"
        named.setdefault(key, option)
    return None


def main(argv: Sequence[str] | None = None) -> int:
    raw_arguments = list(sys.argv[1:] if argv is None else argv)
    # A page URL always starts with a scheme, so a bare "report", "mcp", "log", "bench", "doctor" or "baseline" can only
    # be the subcommand.
    if raw_arguments[:1] == ["report"]:
        return report_main(raw_arguments[1:])
    if raw_arguments[:1] == ["mcp"]:
        return mcp_main(raw_arguments[1:])
    if raw_arguments[:1] == ["log"]:
        return log_main(raw_arguments[1:])
    if raw_arguments[:1] == ["bench"]:
        return bench_command(raw_arguments[1:])
    if raw_arguments[:1] == ["doctor"]:
        return doctor_main(raw_arguments[1:])
    recording = raw_arguments[:1] == ["baseline"]
    if recording:
        raw_arguments = raw_arguments[1:]
    config = _load_config(raw_arguments)
    if config is None:
        return EXIT_USAGE
    arguments = _build_parser(config, recording=recording).parse_args(raw_arguments)
    clash = _same_file(arguments)
    if clash is not None:
        _note(clash)
        return EXIT_USAGE
    baseline: Baseline | None = None
    if not recording and arguments.baseline is not None:
        try:
            baseline = load_baseline(arguments.baseline)
        except BaselineError as error:
            _note(str(error))
            return EXIT_USAGE
    html: str | None = None
    if arguments.html_file is not None:
        urls = _html_file_url(arguments)
        if urls is not None:
            html = _read_html_file(arguments.html_file)
            if html is None:
                return EXIT_USAGE
    else:
        urls = _urls_to_scan(arguments)
    if urls is None:
        return EXIT_USAGE
    # Everything printed or saved passes through this, a second guard after
    # the one around each error, so no part of the endpoint, and no secret in
    # a URL, gets out.
    scrub = output_redactor(os.environ)
    settings = ScanSettings(
        render=arguments.render,
        backend=arguments.backend,
        markdown=not arguments.skip_markdown,
        respect_robots=not arguments.ignore_robots,
        zone=arguments.zone,
        allow_private=arguments.allow_private_addresses,
    )
    pages: list[PageReport] = []

    def report(page: PageReport) -> None:
        page = apply_ignore_rules(page, config.ignore)
        if baseline is not None:
            note = baseline_note(page, baseline)
            if note is not None:
                _note(printable(note))
            page = apply_baseline(page, baseline)
        # A URL loupe refused can have a space in it, which ends a URL scrub finds in text, so the page's own URL
        # loses its secrets whole before any report is made of it.
        page = dataclasses.replace(page, url=redact_url(page.url))
        pages.append(page)
        if not recording and arguments.format == "text":
            print(scrub(render_text(page, arguments.quote_chars)), flush=True)
            print()

    try:
        if html is not None:
            report(_scan_html_file(html, urls[0], arguments))
        else:
            session = ScanSession(settings, environment=os.environ, on_note=_note)
            if session.backend is Backend.BRIGHTDATA and arguments.ignore_robots:
                _note("--ignore-robots only changes the local backend, so it has no effect here")
            with session:
                if arguments.sitemap is not None:
                    listed = _sitemap_urls(session, arguments.sitemap, arguments.sitemap_limit, scrub)
                    if listed is None:
                        if not recording:
                            _append_markdown(
                                arguments.markdown_summary, "### loupe\n\nloupe couldn't read the sitemap.\n"
                            )
                        return EXIT_ERROR
                    urls = list(dict.fromkeys([*urls, *listed]))
                    if not urls:
                        _note("nothing to scan: the sitemap lists no pages on its host")
                        return EXIT_ERROR
                for url in urls:
                    report(session.scan(url))
    except SetupError as error:
        message = scrub(f"loupe couldn't scan: {error}")
        print(scrub(f"loupe: {error}"), file=sys.stderr)
        if not recording:
            _append_markdown(arguments.markdown_summary, f"### loupe\n\n{printable(message)}\n")
        return EXIT_USAGE
    if recording:
        return _record_baseline(arguments.output, pages)
    if len(pages) > 1 and arguments.format == "text":
        print(scrub(summary_table(pages)), flush=True)

    results = scrub_strings([page_to_dict(page, arguments.quote_chars) for page in pages], scrub)
    sarif = scrub_strings(sarif_log(pages, baseline_used=baseline is not None), scrub)
    # Escaped to ASCII, so text from a page can't reach the terminal as a
    # control or direction-changing character; any JSON reader decodes it.
    if arguments.format == "json":
        print(json.dumps(results, indent=2, ensure_ascii=True), flush=True)
    elif arguments.format == "sarif":
        print(json.dumps(sarif, indent=2, ensure_ascii=True), flush=True)
    files: tuple[tuple[Path | None, Callable[[], str]], ...] = (
        (arguments.json_output, lambda: json.dumps(results, indent=2, ensure_ascii=False) + "\n"),
        (arguments.sarif_output, lambda: json.dumps(sarif, indent=2, ensure_ascii=False) + "\n"),
        (arguments.html_output, lambda: render_html_report(pages, quote_limit=arguments.quote_chars, scrub=scrub)),
    )
    for path, text in files:
        if path is None:
            continue
        try:
            # A lone surrogate from a page's script can't be written as UTF-8. Inside a JSON string, the escape
            # backslashreplace writes for it is JSON's own.
            write_text_file(path, text(), errors="backslashreplace")
        except OSError as error:
            print(f"loupe: could not write {path}: {error.strerror}", file=sys.stderr)
            return EXIT_USAGE

    code, reason = _outcome(pages, arguments.fail_on, arguments.overlay_action)
    if code != EXIT_OK:
        _note(f"exit {code}: {reason}")
    if not _append_markdown(arguments.markdown_summary, scrub(summary_markdown(pages, f"Exit {code}: {reason}."))):
        return EXIT_USAGE
    return code


def _sitemap_urls(session: ScanSession, url: str, limit: int, scrub: Callable[[str], str]) -> list[str] | None:
    """The pages to scan from the sitemap at url, after saying what was left out, or None after saying why it couldn't
    be read."""
    try:
        found = session.sitemap_pages(url, limit)
    except SitemapError as error:
        _note(printable(scrub(f"couldn't use the sitemap: {url} {error}")))
        return None
    except PageFetchError as error:
        _note(printable(scrub(f"couldn't read the sitemap: {error}")))
        return None
    _note(printable(_sitemap_summary(found, limit)))
    return list(found.pages)


def _sitemap_summary(found: SitemapPages, limit: int) -> str:
    left_out = []
    if found.over_limit:
        left_out.append(f"{found.over_limit:,} more past --sitemap-limit {limit}")
    if found.unread_sitemaps:
        unread = found.unread_sitemaps
        left_out.append(f"{unread:,} sitemap{' it lists' if unread == 1 else 's it lists'} unread")
    if found.other_hosts:
        left_out.append(f"{found.other_hosts:,} on other hosts")
    if found.not_urls:
        left_out.append(f"{found.not_urls:,} that aren't URLs loupe would request")
    said = f"scanning {_count_pages(len(found.pages))} from the sitemap"
    return said + (f", leaving out {'; '.join(left_out)}" if left_out else "")


def _record_baseline(path: Path, pages: Sequence[PageReport]) -> int:
    """Write the baseline for pages to path, unless a page couldn't be scanned. The exit code, after saying what
    happened. A page whose markdown couldn't be compared still counts: fingerprints don't depend on the markdown."""
    unscanned = [page for page in pages if page.html_error is not None]
    if unscanned:
        _note(
            f"not writing {path}: {_count_pages(len(unscanned))} couldn't be scanned, and a baseline without "
            "their findings would count them all as new later"
        )
        return EXIT_ERROR
    try:
        write_baseline(path, pages)
    except OSError as error:
        _note(f"could not write {path}: {error.strerror or error}")
        return EXIT_USAGE
    findings = sum(len(page.findings) for page in pages)
    print(f"wrote {path}: {findings:,} finding{'' if findings == 1 else 's'} on {_count_pages(len(pages))}")
    return EXIT_OK


def _append_markdown(path: Path | None, markdown: str) -> bool:
    """Add markdown to the end of path, if one was given. False, after saying why, when it couldn't be written."""
    if path is None:
        return True
    try:
        write_text_file(path, markdown, append=True)
    except OSError as error:
        _note(f"could not write {path}: {error.strerror}")
        return False
    return True


def _count_pages(number: int) -> str:
    return "1 page" if number == 1 else f"{number:,} pages"


def _outcome(pages: Sequence[PageReport], fail_on: FailOn, overlay_action: OverlayAction) -> tuple[int, str]:
    """The exit code for the run, and why, in words that follow "exit N: "."""
    incomplete = [page for page in pages if page.html_error is not None or page.markdown_error is not None]
    if incomplete:
        return EXIT_ERROR, f"{_count_pages(len(incomplete))} couldn't be scanned in full"
    # An agent behind loupe mcp set to strip or block such text never gets it, so here it counts as hidden text does.
    overlay_counts = overlay_action is not OverlayAction.FLAG and fail_on is not FailOn.NEVER
    counted = [
        page for page in pages if findings_counted(page, fail_on) or (overlay_counts and page.overlaid_instructions)
    ]
    flags = f"--fail-on {fail_on.value}" + (f", --overlay-action {overlay_action.value}" if overlay_counts else "")
    if counted:
        what = "hidden text" if fail_on is FailOn.HIDDEN else "hidden text worded like instructions to an AI"
        if overlay_counts:
            what += " or text under an overlay worded like instructions to an AI"
        return EXIT_FINDINGS, f"{_count_pages(len(counted))} with {what} ({flags})"
    return EXIT_OK, f"{_count_pages(len(pages))} scanned in full, with nothing {flags} counts"


if __name__ == "__main__":
    sys.exit(main())
