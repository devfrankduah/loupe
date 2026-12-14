# loupe with LlamaIndex

Pages reach a LlamaIndex app two ways: through a reader, for an index, and through a tool an agent calls while it works. loupe covers both, and `loupe bench` measures what it changes for your agent.

```
pip install 'loupe-scan[llamaindex]'
```

## Documents for an index

`LoupeReader` scans each page and hands it on as a `Document` without the text the page hides from people:

```python
from llama_index.core import VectorStoreIndex

from loupe_scan.llamaindex import LoupeReader

documents = LoupeReader(render=True).load_data(["https://devfrankduah.github.io/loupe/test-page/"])
index = VectorStoreIndex.from_documents(documents)
```

`render=True` loads each page in Chromium, which finds text that scripts or layout hide; it needs `pip install 'loupe-scan[render]'` and `playwright install chromium`. A page loupe couldn't scan raises `ScanError`, so nothing reaches your index unchecked. Each document's id is its URL, and [frameworks.md](../frameworks.md) lists what its metadata holds.

## A tool for an agent

An agent that browses needs its fetch tool to go through loupe. This one gives it the same markdown the reader does:

```python
from llama_index.core.tools import FunctionTool

from loupe_scan import ScanError
from loupe_scan.llamaindex import LoupeReader


def fetch_page(url: str) -> str:
    """Fetch a web page and return its content as markdown."""
    try:
        (document,) = LoupeReader(render=True).load_data(url)
    except ScanError as error:
        return f"Error: {error}"
    if document.metadata["loupe_withheld"]:
        return "Error: loupe couldn't take all of the hidden text out of this page, so it isn't shown."
    return document.text


fetch_tool = FunctionTool.from_defaults(fn=fetch_page)
```

Give `fetch_tool` to your agent, such as `FunctionAgent(tools=[fetch_tool], llm=llm)`. A failure comes back as text, so the agent hears why it got no page and carries on. If your agent already reads pages through an MCP client, run `loupe mcp` instead, as [the MCP clients guide](mcp-clients.md) describes, which adds a note on what loupe found and an audit log.

## Measure it

`loupe bench` runs your agent on loupe's canary pages, once reading each page as plain markdown and once through loupe, and reports how often it followed the instruction each one hides. `loupe_scan.bench_llamaindex` turns a function that builds your agent into what `--agent` takes:

```python
# my_agent.py
from llama_index.core.agent.workflow import FunctionAgent
from llama_index.llms.ollama import Ollama

from loupe_scan.bench_llamaindex import llamaindex_agent

make = llamaindex_agent(lambda tools: FunctionAgent(tools=tools, llm=Ollama(model="qwen3:4b-instruct")))
```

```
pip install 'loupe-scan[mcp,render,llamaindex]' llama-index-llms-ollama
playwright install chromium
loupe bench --agent my_agent:make -o bench.md
```

Your agent gets the bench's fetch tool in place of its own, so the bench measures your model and prompt, not your tool. [bench.md](../bench.md) says how to read the report.
