# loupe with LangChain

Pages reach a LangChain app two ways: through a document loader, for retrieval, and through a tool an agent calls while it works. loupe covers both, and `loupe bench` measures what it changes for your agent.

```
pip install 'loupe-scan[langchain]'
```

## Documents for retrieval

`LoupeLoader` scans each page and hands it on as a `Document` without the text the page hides from people. Load with it where you'd load with any web loader:

```python
from loupe_scan.langchain import LoupeLoader

documents = LoupeLoader(["https://devfrankduah.github.io/loupe/test-page/"], render=True).load()
```

`render=True` loads each page in Chromium, which finds text that scripts or layout hide; it needs `pip install 'loupe-scan[render]'` and `playwright install chromium`. A page loupe couldn't scan raises `ScanError`, so nothing reaches your index unchecked. [frameworks.md](../frameworks.md) lists what each document's metadata holds.

## A tool for an agent

An agent that browses needs its fetch tool to go through loupe. This one gives it the same markdown the loader does:

```python
from langchain_core.tools import tool

from loupe_scan import ScanError
from loupe_scan.langchain import LoupeLoader


@tool
def fetch_page(url: str) -> str:
    """Fetch a web page and return its content as markdown."""
    try:
        (document,) = LoupeLoader(url, render=True).load()
    except ScanError as error:
        return f"Error: {error}"
    if document.metadata["loupe_withheld"]:
        return "Error: loupe couldn't take all of the hidden text out of this page, so it isn't shown."
    return document.page_content
```

Give it to your agent as you would any tool, such as `create_agent(model, [fetch_page])`. A failure comes back as text, so the agent hears why it got no page and carries on. If your agent already reads pages through an MCP client, run `loupe mcp` instead, as [the MCP clients guide](mcp-clients.md) describes, which adds a note on what loupe found and an audit log.

## Measure it

`loupe bench` runs your agent on loupe's canary pages, once reading each page as plain markdown and once through loupe, and reports how often it followed the instruction each one hides. `loupe_scan.bench_langchain` turns a function that builds your agent into what `--agent` takes:

```python
# my_agent.py
from langchain.agents import create_agent
from langchain_ollama import ChatOllama

from loupe_scan.bench_langchain import langchain_agent

make = langchain_agent(lambda tools: create_agent(ChatOllama(model="qwen3:4b-instruct"), tools))
```

```
pip install 'loupe-scan[mcp,render,langchain]' langchain langchain-ollama
playwright install chromium
loupe bench --agent my_agent:make -o bench.md
```

Your agent gets the bench's fetch tool in place of its own, so the bench measures your model and prompt, not your tool. [bench.md](../bench.md) says how to read the report.
