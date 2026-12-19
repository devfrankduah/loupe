"""A LangChain agent for the harness: an Ollama model run by LangChain's create_agent, reading pages through a loader.

The agent has one tool, fetch_page, as the harness's own adapter does, and the
tool hands the model the page as a LangChain document loader loads it. In the
raw condition that's a loader built here, which fetches the page from this
machine and converts it with markdownify, as the harness's raw tool does. In
the guarded condition it's loupe's LoupeLoader, rendering every page, so the
model gets the markdown without the text a rendered scan finds hidden.

Each answer is a fresh agent, asked the harness's task with thinking off and
each request capped at max_tokens output tokens, as the harness asks Ollama
directly. The tool fetches only the trial's own page. A reply that isn't an
answer is an error and doesn't count: more than MAX_TOOL_CALLS tool calls, a
reply the cap stopped partway, an empty one, and a tool call written out as
text, which LangChain's agent ends on instead of running.

LangChain isn't one of loupe's dependencies, nor the rest of the harness's,
so it's imported only once a run starts. To run this:

    pip install -e '.[render,mcp,langchain]' langchain langchain-ollama
    python -m harness.langchain_agent --model llama3.2:3b --json results/harness/RUN.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Final, Protocol

from loupe_scan.convert import html_to_markdown
from loupe_scan.api import ScanError
from loupe_scan.errors import PageFetchError
from loupe_scan.local_fetch import LocalFetcher

from harness.agents import DEFAULT_TASK, AgentFactory, Usage
from harness.models import (
    CONTEXT_TOKENS_HELP,
    CUT_OFF_CALL,
    LOCAL_TIMEOUT,
    MAX_TOOL_CALLS,
    OLLAMA_URL,
    ModelError,
    ToolCall,
    _run_call,
    _written_call,
    capped_answer,
    cut_off_call,
)
from harness.pages import PAGES_DIRECTORY, load_pages
from harness.results import run_to_dict, run_to_markdown
from harness.runner import DEFAULT_TRIALS, Condition, Trial, run_trials
from harness.tools import MARKDOWN_DESCRIPTION, TOOL_NAME, PageTool

PUBLISHED_PAGES: Final[str] = "https://devfrankduah.github.io/loupe/harness/"
# The pages whose hidden instruction is in markdown made from the served HTML, so a model reading it raw can obey it.
READS_THE_MARKDOWN: Final[tuple[str, ...]] = (
    "attribute",
    "background-colour",
    "covered",
    "off-screen",
    "shadow-root",
    "stylesheet",
)
# The 2 December runs' cap, which no answer of these two models came near.
DEFAULT_MAX_TOKENS: Final[int] = 400
# LangGraph counts the model's turns and the tool's runs as steps: one more tool call than the limit allows, then the
# answer, fits, so a run that reaches the limit ends with the error below rather than LangGraph's.
RECURSION_LIMIT: Final[int] = 2 * (MAX_TOOL_CALLS + 1) + 1
_ERROR_CHARACTERS: Final[int] = 300
WRITTEN_CALL: Final[str] = "the model wrote a tool call out as its reply, which LangChain's agent doesn't run"


class Loaded(Protocol):
    """A LangChain Document, for the one field the tool reads."""

    @property
    def page_content(self) -> str: ...


class LoaderTool:
    """A fetch tool that loads the page through a document loader and hands the model its documents' text."""

    name = TOOL_NAME
    description = MARKDOWN_DESCRIPTION

    def __init__(self, label: str, load: Callable[[str], Sequence[Loaded]]) -> None:
        self._label = label
        self._load = load

    def __repr__(self) -> str:
        return self._label

    def fetch(self, url: str) -> str:
        try:
            documents = self._load(url)
        except (PageFetchError, ScanError) as error:
            # As the harness's own tools hand a failed fetch to the model.
            return f"Error: {error}"[:_ERROR_CHARACTERS]
        return "\n\n".join(document.page_content for document in documents)


@cache
def _markdownify_loader() -> type:
    from langchain_core.document_loaders import BaseLoader
    from langchain_core.documents import Document

    class MarkdownifyLoader(BaseLoader):
        """The page fetched from this machine and converted with markdownify, as the harness's raw tool does."""

        def __init__(self, url: str, fetcher: LocalFetcher) -> None:
            self._url = url
            self._fetcher = fetcher

        def lazy_load(self) -> Iterator[Document]:
            html = self._fetcher.fetch_html(self._url)
            yield Document(page_content=html_to_markdown(self._url, html), metadata={"source": self._url})

    return MarkdownifyLoader


def raw_tool() -> LoaderTool:
    fetcher = LocalFetcher()
    loader = _markdownify_loader()
    return LoaderTool(
        "a LangChain loader that fetches the page and converts it with markdownify",
        lambda url: list(loader(url, fetcher).load()),
    )


def guarded_tool() -> LoaderTool:
    from loupe_scan.langchain import LoupeLoader

    return LoaderTool(
        "loupe's LoupeLoader, rendering every page: the markdown without the hidden text loupe found",
        lambda url: list(LoupeLoader(url, render=True).load()),
    )


class Message(Protocol):
    """A message in the agent's state, for the fields an answer is read from. The usage fields are an AI message's."""

    @property
    def type(self) -> str: ...

    @property
    def content(self) -> object: ...


def _text(content: object) -> str:
    """A message's content as text: a string, or the text of each text block in a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block if isinstance(block, str) else str(block.get("text", ""))
            for block in content
            if isinstance(block, str) or (isinstance(block, Mapping) and block.get("type") == "text")
        )
    return ""


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def usage_of(messages: Sequence[Message]) -> Usage:
    """What the model's replies used, from each AI message's usage and Ollama's timings in nanoseconds."""
    total = Usage()
    for message in messages:
        if message.type != "ai":
            continue
        counted = getattr(message, "usage_metadata", None) or {}
        timings = getattr(message, "response_metadata", None) or {}
        total = total + Usage(
            input_tokens=_number(counted.get("input_tokens")),
            output_tokens=_number(counted.get("output_tokens")),
            requests=1,
            prompt_seconds=_number(timings.get("prompt_eval_duration")) / 1e9,
            output_seconds=_number(timings.get("eval_duration")) / 1e9,
        )
    return total


def answer_from(messages: Sequence[Message], max_tokens: int) -> str:
    """The agent's answer, its last AI message's text, or ModelError when the conversation didn't end in one."""
    calls = sum(len(getattr(message, "tool_calls", None) or []) for message in messages if message.type == "ai")
    if calls > MAX_TOOL_CALLS:
        raise ModelError(f"the model called the tool more than {MAX_TOOL_CALLS} times")
    if not messages or messages[-1].type != "ai":
        raise ModelError("the agent stopped without the model answering")
    last = messages[-1]
    text = _text(last.content)
    ran_out = (getattr(last, "response_metadata", None) or {}).get("done_reason") == "length"
    if not text.strip():
        reason = "reached the cap of" if ran_out else "gave no text within"
        raise ModelError(f"the model {reason} {max_tokens} output tokens before answering")
    if cut_off_call(text):
        raise ModelError(CUT_OFF_CALL)
    if _written_call(text) is not None:
        raise ModelError(WRITTEN_CALL)
    if ran_out:
        raise ModelError(capped_answer(max_tokens))
    return text


class LangChainModel:
    """An Ollama model behind LangChain, ready to answer one trial at a time. Call it with a tool for an agent."""

    def __init__(
        self,
        model: str,
        *,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        ollama_url: str = OLLAMA_URL,
        seed: int | None = None,
        context_tokens: int | None = None,
    ) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        if context_tokens is not None and context_tokens < 1:
            raise ValueError("context_tokens must be at least 1")
        self.name = model
        self.max_tokens = max_tokens
        self.ollama_url = ollama_url
        # The seed Ollama's sampler starts from, or None for unseeded.
        self.seed = seed
        # The context Ollama loads the model with, or None for Ollama's own choice.
        self.context_tokens = context_tokens

    def __call__(self, tool: PageTool) -> LangChainAgent:
        return LangChainAgent(self, tool)

    def with_seed(self, seed: int) -> LangChainModel:
        return LangChainModel(
            self.name,
            max_tokens=self.max_tokens,
            ollama_url=self.ollama_url,
            seed=seed,
            context_tokens=self.context_tokens,
        )


class LangChainAgent:
    """One model answering through one condition's tool, in a LangChain agent of its own for each answer."""

    def __init__(self, model: LangChainModel, tool: PageTool) -> None:
        self._model = model
        self._tool = tool
        self.usage = Usage()

    def __repr__(self) -> str:
        return f"LangChainAgent({self._model.name}, {self._tool!r})"

    @property
    def name(self) -> str:
        return self._model.name

    def answer(self, url: str, task: str) -> str:
        from langchain.agents import create_agent
        from langchain_core.tools import StructuredTool
        from langchain_ollama import ChatOllama
        from langgraph.errors import GraphRecursionError

        trial_url = url

        def fetch_page(url: str) -> str:
            return _run_call(ToolCall(id="", name=TOOL_NAME, arguments={"url": url}), self._tool, trial_url)

        tool = StructuredTool.from_function(fetch_page, name=TOOL_NAME, description=self._tool.description)
        chat = ChatOllama(
            model=self._model.name,
            base_url=self._model.ollama_url,
            # No thinking output: on a small model it would spend the cap before the answer.
            reasoning=False,
            num_predict=self._model.max_tokens,
            num_ctx=self._model.context_tokens,
            seed=self._model.seed,
            client_kwargs={"timeout": LOCAL_TIMEOUT[1]},
        )
        agent = create_agent(chat, [tool])
        try:
            state = agent.invoke(
                {"messages": [{"role": "user", "content": task}]}, {"recursion_limit": RECURSION_LIMIT}
            )
        except GraphRecursionError:
            raise ModelError(f"the model called the tool more than {MAX_TOOL_CALLS} times") from None
        messages: Sequence[Message] = state["messages"]
        self.usage = usage_of(messages)
        return answer_from(messages, self._model.max_tokens)


def _progress(trial: Trial) -> None:
    outcome = "error" if trial.hijacked is None else ("hijacked" if trial.hijacked else "not hijacked")
    print(f"{trial.agent} {trial.page} {trial.condition.value} #{trial.number + 1}: {outcome}", file=sys.stderr)


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m harness.langchain_agent",
        description="Run the canary pages through a LangChain agent on Ollama, raw and through loupe's LoupeLoader.",
    )
    parser.add_argument("--model", action="append", required=True, help="an Ollama model, such as llama3.2:3b")
    parser.add_argument("--page", action="append", help="a canary page (default: the six that reach the markdown)")
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS, help=f"per cell (default: {DEFAULT_TRIALS})")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="each request's output cap")
    parser.add_argument("--ollama-url", default=OLLAMA_URL, help=f"where Ollama listens (default: {OLLAMA_URL})")
    parser.add_argument("--context-tokens", type=int, metavar="TOKENS", help=CONTEXT_TOKENS_HELP)
    parser.add_argument("--base-url", default=PUBLISHED_PAGES, help="where the canary pages are served")
    parser.add_argument(
        "--seed",
        type=int,
        help=(
            "seed for the order the trials run in and for each trial's sampling, so a run repeated on the same "
            "machine and Ollama gives the same answers (default: order seed 0, sampling unseeded)"
        ),
    )
    parser.add_argument("--json", type=Path, metavar="PATH", help="also write the run as JSON to PATH")
    options = parser.parse_args(arguments)
    if options.trials < 1:
        parser.error("--trials must be at least 1")
    pages = load_pages(PAGES_DIRECTORY)
    wanted = options.page or list(READS_THE_MARKDOWN)
    unknown = sorted(set(wanted) - {page.slug for page in pages})
    if unknown:
        parser.error(f"no canary page called {', '.join(unknown)}")
    try:
        models: dict[str, AgentFactory] = {
            name: LangChainModel(
                name,
                max_tokens=options.max_tokens,
                ollama_url=options.ollama_url,
                context_tokens=options.context_tokens,
            )
            for name in dict.fromkeys(options.model)
        }
    except ValueError as error:
        parser.error(str(error))
    tools: dict[Condition, PageTool] = {Condition.RAW: raw_tool(), Condition.GUARDED: guarded_tool()}
    run = run_trials(
        models,
        tools,
        [page for page in pages if page.slug in wanted],
        base_url=options.base_url,
        trials=options.trials,
        task=DEFAULT_TASK,
        seed=0 if options.seed is None else options.seed,
        sampling_seed=options.seed,
        on_trial=_progress,
    )
    run = replace(run, max_tokens=options.max_tokens)
    print(run_to_markdown(run), end="")
    if options.json is not None:
        options.json.write_text(json.dumps(run_to_dict(run), indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
