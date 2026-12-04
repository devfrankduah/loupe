"""What loupe_scan.langchain and loupe_scan.llamaindex hand on for each page, whichever framework takes it."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from loupe_scan.api import BackendName, Scanner, ScanResult
from loupe_scan.backend import Backend


@dataclass(frozen=True)
class LoaderSettings:
    render: bool = False
    backend: Backend | BackendName | None = None
    respect_robots: bool = True
    allow_private: bool = False


def url_list(urls: str | Iterable[str]) -> list[str]:
    """urls as a list, with one URL given as a string taken whole rather than one character at a time."""
    return [urls] if isinstance(urls, str) else list(urls)


def page_metadata(result: ScanResult, *, withheld: bool) -> dict[str, str | int | bool]:
    """What a document's metadata says about the scan: values every vector store takes, and none of the hidden text."""
    return {
        "source": result.url,
        "loupe_verdict": result.verdict,
        "loupe_hidden_text": len(result.hidden_text),
        "loupe_instruction_like": len(result.instruction_like),
        "loupe_scan_mode": result.mode.value,
        "loupe_withheld": withheld,
    }


def scanned_pages(urls: list[str], settings: LoaderSettings) -> Iterator[tuple[str, dict[str, str | int | bool]]]:
    """Each page's markdown without its hidden text, empty when loupe couldn't take all of it out, and its metadata.

    Raises ScanError for a page loupe couldn't scan, so no page reaches the model unchecked.
    """
    with Scanner(
        render=settings.render,
        backend=settings.backend,
        respect_robots=settings.respect_robots,
        allow_private=settings.allow_private,
    ) as scanner:
        for url in urls:
            result = scanner.scan(url)
            text = result.markdown_without_hidden_text()
            yield ("" if text is None else text), page_metadata(result, withheld=text is None)
