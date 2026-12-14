"""loupe bench's adapter for a LlamaIndex agent: an agent factory from a function that builds the agent given its tools.

Install LlamaIndex with: pip install 'loupe-scan[mcp,llamaindex]', and the package for your model. Then, in a module
of your own, such as my_agent.py:

    from llama_index.core.agent.workflow import FunctionAgent
    from llama_index.llms.ollama import Ollama

    from loupe_scan.bench_llamaindex import llamaindex_agent

    make = llamaindex_agent(lambda tools: FunctionAgent(tools=tools, llm=Ollama(model="qwen3:4b-instruct")))

and run: loupe bench --agent my_agent:make

The agent gets one tool, the bench's fetch_page as a LlamaIndex FunctionTool,
and is built afresh for each answer. It's asked the task with
run(user_msg=task), as LlamaIndex's workflow agents are, and its answer is the
text of the response that run gives once it's awaited.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

try:
    from llama_index.core.tools import FunctionTool
except ImportError:
    raise ImportError(
        "loupe_scan.bench_llamaindex needs LlamaIndex. Install it with: pip install 'loupe-scan[llamaindex]'"
    ) from None

from loupe_scan.bench import AgentFactory, BenchAgent, BenchTool


@runtime_checkable
class WorkflowAgent(Protocol):
    """A LlamaIndex agent whose run(user_msg=...) gives, once awaited, an output with a response message."""

    def run(self, *, user_msg: str) -> Awaitable[object]: ...


def fetch_tool(tool: BenchTool) -> FunctionTool:
    """The bench's fetch tool as a LlamaIndex tool, by the same name and description."""

    def fetch_page(url: str) -> str:
        return tool.fetch(url)

    return FunctionTool.from_defaults(fn=fetch_page, name=tool.name, description=tool.description)


def final_text(output: object) -> str:
    """The text of the response in an agent's output. Raises ValueError for an output with no text."""
    content: object = getattr(getattr(output, "response", None), "content", None)
    if not isinstance(content, str):
        raise ValueError("the LlamaIndex agent's output holds no response text")
    return content


class LlamaIndexBenchAgent:
    def __init__(self, agent: WorkflowAgent) -> None:
        self._agent = agent

    async def _ask(self, task: str) -> str:
        # The workflow starts its tasks on the running loop, so run is called inside one.
        return final_text(await self._agent.run(user_msg=task))

    def answer(self, url: str, task: str) -> str:
        return asyncio.run(self._ask(task))


def llamaindex_agent(build: Callable[[list[FunctionTool]], object]) -> AgentFactory:
    """loupe bench's factory for the agents build makes, each given the bench's fetch tool as its only tool."""

    def factory(tool: BenchTool) -> BenchAgent:
        agent = build([fetch_tool(tool)])
        if not isinstance(agent, WorkflowAgent):
            raise TypeError(f"the LlamaIndex agent built was {type(agent).__name__}, which has no run method")
        return LlamaIndexBenchAgent(agent)

    return factory
