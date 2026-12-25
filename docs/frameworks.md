# Use with LangChain or LlamaIndex

loupe has a document loader for each. It scans every page before the page reaches the model and hands it on as markdown without the text the page hides from people, the same markdown `loupe mcp`'s `fetch_page` returns in strip mode. Install the extra for the framework you use:

```
pip install 'loupe-scan[langchain]'
pip install 'loupe-scan[llamaindex]'
```

## LangChain

`LoupeLoader` takes a URL or a list of them, and `load()` or `lazy_load()` gives a `Document` for each page:

```python
from loupe_scan.langchain import LoupeLoader

loader = LoupeLoader(["https://devfrankduah.github.io/loupe/test-page/"])
for document in loader.lazy_load():
    print(document.metadata["source"], document.metadata["loupe_verdict"])
```

## LlamaIndex

`LoupeReader`'s `load_data()` and `lazy_load_data()` take a URL or a list of them:

```python
from loupe_scan.llamaindex import LoupeReader

documents = LoupeReader().load_data(["https://devfrankduah.github.io/loupe/test-page/"])
```

Hand the documents to an index as you would any reader's, with `VectorStoreIndex.from_documents(documents)` for one. Each document's id is its URL.

## What each document holds

The text, LangChain's `page_content` or LlamaIndex's `text`, is `ScanResult.markdown_without_hidden_text()`: the page as markdown with every piece of hidden text loupe found taken out, and every run of invisible characters. The metadata never holds hidden text. It has:

- `source`: the page's URL.
- `loupe_verdict`: the line the command prints first, such as `No hidden text found.` Its wording can change between releases.
- `loupe_hidden_text` and `loupe_instruction_like`: how many pieces of hidden text loupe found, and how many of them read like instructions to an AI.
- `loupe_scan_mode`: `static` for the markup scan, `rendered` with `render=True`.
- `loupe_withheld`: True when loupe couldn't take all of the hidden text out, or stopped checking the page's style rules at its limit, in which case the text is empty.

Both take `scan()`'s `render`, `backend`, `respect_robots` and `allow_private`. The pages are scanned one at a time, as the framework asks for them, with one `Scanner`, so each site's robots.txt is read once. A page loupe couldn't scan, such as one the site blocked, raises `ScanError` instead of reaching the model unchecked.

Without `render=True` a loader reads the markup alone, which can't see text drawn over other text, among the things only a browser can judge. On loupe's [covered canary page](harness/covered/), `LoupeLoader`'s default hands on the page's hidden instruction, and with `render=True` it doesn't. [hijack-rates.md](hijack-rates.md#through-a-langchain-agent) measures a LangChain agent reading the canary pages through `LoupeLoader` with `render=True`.

What strip mode can't promise holds here too, and [mcp.md](mcp.md#what-strip-cant-promise) lists it: loupe's markdown is its own conversion, and a page also fetched some other way wasn't checked.
