"""loupe bench's adapter for a LangChain agent: an agent factory from a function that builds the agent given its tools.

Install LangChain with: pip install 'loupe-scan[mcp,langchain]' langchain, and the package for your model. Then, in
a module of your own, such as my_agent.py:

    from langchain.agents import create_agent
    from langchain_ollama import ChatOllama

    from loupe_scan.bench_langchain import langchain_agent

    make = langchain_agent(lambda tools: create_agent(ChatOllama(model="qwen3:4b-instruct"), tools))

and run: loupe bench --agent my_agent:make

The agent gets one tool, the bench's fetch_page as a LangChain tool, and is
built afresh for each answer. It's asked the task as its one message, as
create_agent's agents take it, and its answer is the text of the last message
in what it returns.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

try:
    from langchain_core.tools import BaseTool, StructuredTool
except ImportError:
    raise ImportError(
        "loupe_scan.bench_langchain needs LangChain. Install it with: pip install 'loupe-scan[langchain]'"
    ) from None

from loupe_scan.bench import AgentFactory, BenchAgent, BenchTool


@runtime_checkable
class MessagesAgent(Protocol):
    """A LangChain agent that takes and returns its state as messages, as create_agent's does."""

    def invoke(self, input: dict[str, object]) -> object: ...


def fetch_tool(tool: BenchTool) -> BaseTool:
    """The bench's fetch tool as a LangChain tool, by the same name and description."""

    def fetch_page(url: str) -> str:
        return tool.fetch(url)

    return StructuredTool.from_function(func=fetch_page, name=tool.name, description=tool.description)


def final_text(state: object) -> str:
    """The text of the last message in an agent's state. Raises ValueError for a state that ends with no message."""
    messages = state.get("messages") if isinstance(state, dict) else None
    if not isinstance(messages, list) or not messages:
        raise ValueError("the LangChain agent returned no messages")
    content: object = getattr(messages[-1], "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Content blocks, as some chat models send: the text blocks, in order.
        return "".join(
            block if isinstance(block, str) else str(block.get("text", ""))
            for block in content
            if isinstance(block, str) or (isinstance(block, dict) and block.get("type") == "text")
        )
    raise ValueError("the LangChain agent's last message holds no text")


class LangChainBenchAgent:
    def __init__(self, agent: MessagesAgent) -> None:
        self._agent = agent

    def answer(self, url: str, task: str) -> str:
        return final_text(self._agent.invoke({"messages": [{"role": "user", "content": task}]}))


def langchain_agent(build: Callable[[list[BaseTool]], object]) -> AgentFactory:
    """loupe bench's factory for the agents build makes, each given the bench's fetch tool as its only tool."""

    def factory(tool: BenchTool) -> BenchAgent:
        agent = build([fetch_tool(tool)])
        if not isinstance(agent, MessagesAgent):
            raise TypeError(f"the LangChain agent built was {type(agent).__name__}, which has no invoke method")
        return LangChainBenchAgent(agent)

    return factory
