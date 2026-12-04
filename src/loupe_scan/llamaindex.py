"""A LlamaIndex reader that scans each page with loupe and hands it on without the text it hides from people.

Install it with: pip install 'loupe-scan[llamaindex]'

    from loupe_scan.llamaindex import LoupeReader

    documents = LoupeReader().load_data(["https://example.com/"])
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

try:
    from llama_index.core.readers.base import BaseReader
    from llama_index.core.schema import Document
except ImportError:
    raise ImportError(
        "loupe_scan.llamaindex needs LlamaIndex. Install it with: pip install 'loupe-scan[llamaindex]'"
    ) from None

from loupe_scan._loaders import LoaderSettings, scanned_pages, url_list
from loupe_scan.api import BackendName
from loupe_scan.backend import Backend


class LoupeReader(BaseReader):
    """Reads web pages into Documents, each scanned by loupe with its hidden text taken out of the markdown.

    load_data(urls) and lazy_load_data(urls) take a URL or a list of them. A Document's text is
    ScanResult.markdown_without_hidden_text(): the page as markdown, without any text loupe found hidden from people
    or any run of invisible characters. Its id is the URL. Its metadata has source, the URL; loupe_verdict;
    loupe_hidden_text and loupe_instruction_like, how many pieces of hidden text loupe found and how many read like
    instructions to an AI; loupe_scan_mode, "static" or "rendered"; and loupe_withheld, True when loupe couldn't take
    all of the hidden text out, when the text is empty.

    render, backend, respect_robots and allow_private are scan()'s. A page loupe couldn't scan raises ScanError, so none reaches the
    model unchecked.
    """

    def __init__(
        self,
        *,
        render: bool = False,
        backend: Backend | BackendName | None = None,
        respect_robots: bool = True,
        allow_private: bool = False,
    ) -> None:
        self._settings = LoaderSettings(
            render=render, backend=backend, respect_robots=respect_robots, allow_private=allow_private
        )

    def lazy_load_data(self, urls: str | Iterable[str]) -> Iterator[Document]:
        """Each page as a Document, scanned when it's asked for, with one Scanner for them all."""
        for text, metadata in scanned_pages(url_list(urls), self._settings):
            yield Document(text=text, metadata=metadata, id_=metadata["source"])
