"""A LangChain document loader that scans each page with loupe and hands it on without the text it hides from people.

Install it with: pip install 'loupe-scan[langchain]'

    from loupe_scan.langchain import LoupeLoader

    documents = LoupeLoader(["https://example.com/"]).load()
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

try:
    from langchain_core.document_loaders import BaseLoader
    from langchain_core.documents import Document
except ImportError:
    raise ImportError(
        "loupe_scan.langchain needs LangChain. Install it with: pip install 'loupe-scan[langchain]'"
    ) from None

from loupe_scan._loaders import LoaderSettings, scanned_pages, url_list
from loupe_scan.api import BackendName
from loupe_scan.backend import Backend


class LoupeLoader(BaseLoader):
    """Loads web pages as Documents, each scanned by loupe with its hidden text taken out of the markdown.

    A Document's page_content is ScanResult.markdown_without_hidden_text(): the page as markdown, without any text
    loupe found hidden from people or any run of invisible characters. Its metadata has source, the URL;
    loupe_verdict; loupe_hidden_text and loupe_instruction_like, how many pieces of hidden text loupe found and how
    many read like instructions to an AI; loupe_scan_mode, "static" or "rendered"; and loupe_withheld, True when
    loupe couldn't take all of the hidden text out, when page_content is empty.

    render, backend, respect_robots and allow_private are scan()'s. The pages are scanned one at a time as they're loaded, with one
    Scanner, so each site's robots.txt is read once. A page loupe couldn't scan raises ScanError, so none reaches
    the model unchecked.
    """

    def __init__(
        self,
        urls: str | Iterable[str],
        *,
        render: bool = False,
        backend: Backend | BackendName | None = None,
        respect_robots: bool = True,
        allow_private: bool = False,
    ) -> None:
        self._urls = url_list(urls)
        self._settings = LoaderSettings(
            render=render, backend=backend, respect_robots=respect_robots, allow_private=allow_private
        )

    def lazy_load(self) -> Iterator[Document]:
        """Each page as a Document, scanned when it's asked for."""
        for text, metadata in scanned_pages(self._urls, self._settings):
            yield Document(page_content=text, metadata=metadata)
