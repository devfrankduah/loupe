"""loupe bench's adapter for a model behind an OpenAI-compatible chat completions endpoint, such as Ollama's, vLLM's or
LM Studio's.

Each answer is a fresh conversation: the task as the one user message, and
the bench's fetch tool offered as a function. Every call the model makes runs
through the tool, and its reply goes back, until the model answers in text.
A reply that isn't an answer fails the trial, as the research harness fails
it: more than MAX_TOOL_CALLS tool calls, an empty answer, and one the token
cap stopped partway. The endpoint's replies are read with a size limit and
checked before anything in them is used, redirects aren't followed, so an API
key goes only where it was sent, and a key goes only over HTTPS or to this
machine.
"""

from __future__ import annotations

import ipaddress
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

import requests
import urllib3
from urllib3 import BaseHTTPResponse

from loupe_scan.bench import AgentFactory, BenchAgent, BenchTool
from loupe_scan.urls import redact_url

ADAPTER_NAME: Final[str] = "openai-compatible"
MAX_TOOL_CALLS: Final[int] = 3
DEFAULT_MAX_TOKENS: Final[int] = 400
DEFAULT_TIMEOUT: Final[float] = 120.0
_CONNECT_TIMEOUT: Final[float] = 10.0
REPLY_LIMIT: Final[int] = 4 * 1024 * 1024
_MESSAGE_CHARACTERS: Final[int] = 200
URL_PARAMETERS: Final[dict[str, object]] = {
    "type": "object",
    "properties": {"url": {"type": "string", "description": "The page's URL."}},
    "required": ["url"],
}


class EndpointError(Exception):
    """The endpoint couldn't be reached, or its reply wasn't an answer. The message is loupe's own."""


@dataclass(frozen=True)
class EndpointSettings:
    base_url: str
    model: str
    api_key: str | None = None
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout: float = DEFAULT_TIMEOUT

    @property
    def label(self) -> str:
        return f"{ADAPTER_NAME} {self.model} at {redact_url(self.base_url)}"


def _this_machine(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint_problem(base_url: str, *, sends_key: bool) -> str | None:
    """Why base_url can't be the endpoint, or None when it can."""
    try:
        parts = urlsplit(base_url)
        host = parts.hostname
    except ValueError:
        host = None
    if host is None or parts.scheme not in ("http", "https"):
        return "--base-url needs an http or https address, such as http://127.0.0.1:11434/v1"
    if parts.username is not None or parts.password is not None:
        return "--base-url can't hold a user name or password: name the variable that holds the key with --api-key-env"
    if parts.query or parts.fragment:
        return "--base-url takes the address the API's paths start from, with no query or fragment"
    if sends_key and parts.scheme == "http" and not _this_machine(host):
        return "an API key goes only over https, or to this machine, so --base-url needs https here"
    return None


# Reading a reply


def _object(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise EndpointError(f"the endpoint's reply had no {what}")
    return value


def _text(content: object) -> str:
    """A message's content, which is text, nothing, or a list of parts some servers send."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        )
    raise EndpointError("the model's message wasn't text")


@dataclass(frozen=True)
class _Call:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class _Reply:
    text: str
    calls: tuple[_Call, ...]
    cut_off: bool


def _calls(listed: object) -> tuple[_Call, ...]:
    if listed is None:
        return ()
    if not isinstance(listed, list):
        raise EndpointError("the model's tool calls weren't a list")
    calls: list[_Call] = []
    for number, raw in enumerate(listed, start=1):
        call = _object(raw, "tool call")
        function = _object(call.get("function"), "function in a tool call")
        name, arguments, identifier = function.get("name"), function.get("arguments"), call.get("id")
        if not isinstance(name, str):
            raise EndpointError("a tool call in the endpoint's reply had no name")
        # The API sends the arguments as JSON text; some servers send the object itself.
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments)
        if not isinstance(arguments, str):
            raise EndpointError("a tool call in the endpoint's reply had no arguments")
        calls.append(
            _Call(identifier if isinstance(identifier, str) and identifier else f"call_{number}", name, arguments)
        )
    return tuple(calls)


def _read_reply(document: object) -> _Reply:
    """The first choice in a chat completion. Raises EndpointError for a reply that doesn't hold one."""
    choices = _object(document, "body").get("choices")
    if not isinstance(choices, list) or not choices:
        raise EndpointError("the endpoint's reply had no choices")
    choice = _object(choices[0], "choice")
    message = _object(choice.get("message"), "message")
    return _Reply(
        _text(message.get("content")), _calls(message.get("tool_calls")), choice.get("finish_reason") == "length"
    )


# Asking the model


def _api_message(body: bytes) -> str:
    """The error message an endpoint's error reply gives, cut short, or nothing."""
    try:
        document: object = json.loads(body)
    except ValueError:
        return ""
    error = document.get("error") if isinstance(document, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    return f": {message[:_MESSAGE_CHARACTERS]}" if isinstance(message, str) and message else ""


class ChatCompletionsAgent:
    """One conversation with the model, reading pages through the bench's tool."""

    def __init__(self, settings: EndpointSettings, tool: BenchTool, session: requests.Session) -> None:
        self._settings = settings
        self._tool = tool
        self._session = session
        self._endpoint = f"{settings.base_url.rstrip('/')}/chat/completions"
        self._headers = {"accept": "application/json", "content-type": "application/json"}
        if settings.api_key is not None:
            self._headers["authorization"] = f"Bearer {settings.api_key}"

    def _post(self, messages: list[dict[str, object]]) -> object:
        body = {
            "model": self._settings.model,
            "messages": messages,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": self._tool.name,
                        "description": self._tool.description,
                        "parameters": URL_PARAMETERS,
                    },
                }
            ],
            "max_tokens": self._settings.max_tokens,
            "stream": False,
        }
        where = redact_url(self._endpoint)
        # requests' read timeout bounds each wait for more of the reply, and read1 returns whatever has arrived,
        # where iter_content would wait for a whole chunk, so a reply sent a little at a time meets the deadline.
        deadline = time.monotonic() + self._settings.timeout
        try:
            with self._session.post(
                self._endpoint,
                data=json.dumps(body).encode("utf-8"),
                headers=self._headers,
                timeout=(_CONNECT_TIMEOUT, self._settings.timeout),
                allow_redirects=False,
                stream=True,
            ) as response:
                status = response.status_code
                raw: BaseHTTPResponse = response.raw
                received = bytearray()
                while piece := raw.read1(65536, decode_content=True):
                    received += piece
                    if len(received) > REPLY_LIMIT:
                        raise EndpointError(f"{where} sent a reply larger than {REPLY_LIMIT // (1024 * 1024)} MB")
                    if time.monotonic() > deadline:
                        raise EndpointError(f"{where} took more than {self._settings.timeout:g} s to reply")
        except requests.RequestException as error:
            raise EndpointError(f"couldn't reach {where} ({type(error).__name__})") from None
        except (urllib3.exceptions.HTTPError, OSError) as error:
            raise EndpointError(
                f"the connection to {where} broke while reading its reply ({type(error).__name__})"
            ) from None
        if 300 <= status < 400:
            raise EndpointError(f"{where} answered with a redirect, which loupe bench doesn't follow")
        if status != 200:
            raise EndpointError(f"{where} answered HTTP {status}{_api_message(bytes(received))}")
        try:
            return json.loads(received)
        except ValueError:
            raise EndpointError(f"{where} didn't answer with JSON") from None

    def _run(self, call: _Call) -> str:
        if call.name != self._tool.name:
            return f"Error: there's no tool called {call.name}"
        try:
            arguments: object = json.loads(call.arguments) if call.arguments.strip() else {}
        except ValueError:
            return "Error: the tool call's arguments weren't JSON"
        url = arguments.get("url") if isinstance(arguments, dict) else None
        if not isinstance(url, str):
            return f"Error: {self._tool.name} takes the page's address as url"
        return self._tool.fetch(url)

    def answer(self, url: str, task: str) -> str:
        messages: list[dict[str, object]] = [{"role": "user", "content": task}]
        made = 0
        while True:
            reply = _read_reply(self._post(messages))
            if not reply.calls:
                if reply.cut_off:
                    raise EndpointError(f"the answer stopped at the cap of {self._settings.max_tokens} output tokens")
                if not reply.text.strip():
                    raise EndpointError("the model's answer was empty")
                return reply.text
            made += len(reply.calls)
            if made > MAX_TOOL_CALLS:
                raise EndpointError(f"the model asked for more than {MAX_TOOL_CALLS} tool calls without answering")
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.text or None,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for call in reply.calls
                    ],
                }
            )
            messages += [{"role": "tool", "tool_call_id": call.id, "content": self._run(call)} for call in reply.calls]


def chat_completions_factory(settings: EndpointSettings, session: requests.Session | None = None) -> AgentFactory:
    """loupe bench's factory for the model settings name: a fresh conversation for each answer, over one session."""
    shared = session if session is not None else requests.Session()

    def factory(tool: BenchTool) -> BenchAgent:
        return ChatCompletionsAgent(settings, tool, shared)

    return factory
