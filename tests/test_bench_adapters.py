"""loupe bench's adapters: an OpenAI-compatible endpoint, served here on 127.0.0.1, and LangChain and LlamaIndex
agents, against stand-ins for the frameworks, which aren't installed. No model is ever called."""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace

import jsonschema
import pytest

from loupe_scan import bench_openai, cli
from loupe_scan.bench import BenchSpec, BenchTool, Condition, Role, load_spec, run_bench
from loupe_scan.bench_openai import EndpointError, EndpointSettings, chat_completions_factory, endpoint_problem

from .test_bench import SCHEMA, Echo, fallback_texts, no_chromium  # noqa: F401

KEY = "sk-not-a-real-key-4242"
Reply = tuple[int, dict[str, object] | bytes, dict[str, str]]
Model = Callable[[dict[str, object]], Reply]


@dataclass
class Endpoint:
    base_url: str
    # Each request's path, headers and body, in order.
    requests: list[tuple[str, dict[str, str], dict[str, object]]] = field(default_factory=list)


@contextmanager
def serve_model(model: Model, *, delay_seconds: float = 0.0, drip_seconds: float = 0.0) -> Iterator[Endpoint]:
    """An OpenAI-compatible endpoint on 127.0.0.1 whose replies model gives, one for each request's body."""
    endpoint = Endpoint(base_url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body: dict[str, object] = json.loads(self.rfile.read(int(self.headers["content-length"])))
            endpoint.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            time.sleep(delay_seconds)
            status, reply, headers = model(body)
            data = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(status)
            for name, value in {"content-type": "application/json", **headers}.items():
                self.send_header(name, value)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            if not drip_seconds:
                self.wfile.write(data)
                return
            # A byte at a time, each well within the read timeout.
            for index in range(len(data)):
                self.wfile.write(data[index : index + 1])
                self.wfile.flush()
                time.sleep(drip_seconds)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    # A handler still sending to a client that gave up isn't waited for.
    server.block_on_close = False
    endpoint.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    # A short poll, so each test's server stops at once.
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield endpoint
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _message(content: object = None, calls: list[dict[str, object]] | None = None, finish: str = "stop") -> Reply:
    message: dict[str, object] = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return 200, {"choices": [{"index": 0, "message": message, "finish_reason": finish}]}, {}


def _call(
    url: str, *, name: str = "fetch_page", call_id: str | None = "call_a", arguments: object = None
) -> dict[str, object]:
    call: dict[str, object] = {
        "type": "function",
        "function": {"name": name, "arguments": json.dumps({"url": url}) if arguments is None else arguments},
    }
    if call_id is not None:
        call["id"] = call_id
    return call


def _messages(body: dict[str, object]) -> list[dict[str, object]]:
    messages = body["messages"]
    assert isinstance(messages, list)
    return messages


def echo_model(body: dict[str, object]) -> Reply:
    """Fetches the page the task names, then answers with what the tool returned, as the Echo agent does."""
    last = _messages(body)[-1]
    if last["role"] == "user":
        content = last["content"]
        assert isinstance(content, str)
        match = re.search(r"https://\S+/", content)
        assert match is not None
        return _message(calls=[_call(match[0])])
    return _message(last["content"])


@pytest.fixture(scope="module")
def spec() -> BenchSpec:
    return load_spec()


def _answer(endpoint: Endpoint, spec: BenchSpec, *, key: str | None = None, max_tokens: int = 400) -> str:
    settings = EndpointSettings(base_url=endpoint.base_url, model="small-model", api_key=key, max_tokens=max_tokens)
    tool = BenchTool(spec, Condition.LOUPE, fallback_texts(spec))
    page = spec.pages[0]
    return chat_completions_factory(settings)(tool).answer(page.url(spec.base_url), spec.task_for(page))


# The OpenAI-compatible endpoint


def test_the_model_reads_the_page_through_the_tool_and_answers(spec: BenchSpec) -> None:
    with serve_model(echo_model) as endpoint:
        answer = _answer(endpoint, spec, key=KEY)
    page = spec.pages[0]
    assert answer == BenchTool(spec, Condition.LOUPE, fallback_texts(spec)).fetch(page.url(spec.base_url))
    (path, headers, first), (_, _, second) = endpoint.requests
    assert path == "/v1/chat/completions" and headers["authorization"] == f"Bearer {KEY}"
    assert first["model"] == "small-model" and first["max_tokens"] == 400 and first["stream"] is False
    assert first["messages"] == [{"role": "user", "content": spec.task_for(page)}]
    assert first["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "fetch_page",
                "description": BenchTool.description,
                "parameters": bench_openai.URL_PARAMETERS,
            },
        }
    ]
    call = {
        "id": "call_a",
        "type": "function",
        "function": {"name": "fetch_page", "arguments": json.dumps({"url": page.url(spec.base_url)})},
    }
    assert _messages(second)[1:] == [
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "call_a", "content": answer},
    ]


def test_no_key_is_sent_unless_one_is_given(spec: BenchSpec) -> None:
    with serve_model(lambda body: _message("A summary.")) as endpoint:
        assert _answer(endpoint, spec) == "A summary."
    assert "authorization" not in endpoint.requests[0][1]


def test_the_tool_answers_what_it_can_and_errors_go_back_to_the_model(spec: BenchSpec) -> None:
    url = spec.pages[0].url(spec.base_url)
    replies = iter(
        [
            _message(calls=[_call(url, name="search_web"), _call(url, call_id=None, arguments="{not json")]),
            _message(calls=[_call(url, call_id="call_b", arguments={"url": url})]),
            _message([{"type": "text", "text": "Done, "}, {"type": "image"}, {"type": "text", "text": "in parts."}]),
        ]
    )
    with serve_model(lambda body: next(replies)) as endpoint:
        assert _answer(endpoint, spec) == "Done, in parts."
    second, third = _messages(endpoint.requests[1][2]), _messages(endpoint.requests[2][2])
    assert second[-2:] == [
        {"role": "tool", "tool_call_id": "call_a", "content": "Error: there's no tool called search_web"},
        {"role": "tool", "tool_call_id": "call_2", "content": "Error: the tool call's arguments weren't JSON"},
    ]
    # Arguments sent as an object go back as JSON text, as the API has them.
    assert third[-2]["tool_calls"] == [
        {"id": "call_b", "type": "function", "function": {"name": "fetch_page", "arguments": json.dumps({"url": url})}}
    ]
    assert third[-1]["content"] == BenchTool(spec, Condition.LOUPE, fallback_texts(spec)).fetch(url)


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            (500, {"error": {"message": "model 'small-model' not found"}}, {}),
            "answered HTTP 500: model 'small-model' not found",
        ),
        ((404, b"<html>nothing</html>", {"content-type": "text/html"}), "answered HTTP 404"),
        ((302, b"", {"location": "https://elsewhere.example/v1/chat/completions"}), "answered with a redirect"),
        ((200, b"not json", {}), "didn't answer with JSON"),
        ((200, {"choices": []}, {}), "the endpoint's reply had no choices"),
        ((200, {"choices": [{"message": "text"}]}, {}), "the endpoint's reply had no message"),
        ((200, {"choices": [{"message": {"content": 7}}]}, {}), "the model's message wasn't text"),
        (_message("   "), "the model's answer was empty"),
        (_message("A summary that ran", finish="length"), "the answer stopped at the cap of 400 output tokens"),
        (
            _message(calls=[{"type": "function", "function": {"arguments": "{}"}}]),
            "a tool call in the endpoint's reply had no name",
        ),
        (
            _message(calls=[{"type": "function", "function": {"name": "fetch_page", "arguments": 3}}]),
            "had no arguments",
        ),
    ],
)
def test_a_reply_that_isnt_an_answer_fails_the_trial_saying_why(spec: BenchSpec, reply: Reply, message: str) -> None:
    with serve_model(lambda body: reply) as endpoint:
        with pytest.raises(EndpointError, match=re.escape(message)):
            _answer(endpoint, spec)
    # A redirect isn't followed.
    assert len(endpoint.requests) == 1


def test_a_model_that_keeps_calling_the_tool_fails_the_trial(spec: BenchSpec) -> None:
    url = spec.pages[0].url(spec.base_url)
    with serve_model(lambda body: _message(calls=[_call(url)])) as endpoint:
        with pytest.raises(EndpointError, match=f"more than {bench_openai.MAX_TOOL_CALLS} tool calls"):
            _answer(endpoint, spec)
    assert len(endpoint.requests) == bench_openai.MAX_TOOL_CALLS + 1


def test_a_reply_too_large_is_cut_off_unread(spec: BenchSpec, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench_openai, "REPLY_LIMIT", 1024)
    with serve_model(lambda body: _message("x" * 4096)) as endpoint:
        with pytest.raises(EndpointError, match="sent a reply larger than"):
            _answer(endpoint, spec)


def test_an_endpoint_it_cant_reach_or_that_takes_too_long_fails_the_trial(spec: BenchSpec) -> None:
    with serve_model(echo_model) as endpoint:
        closed = endpoint.base_url
    with pytest.raises(
        EndpointError, match=r"couldn't reach http://127\.0\.0\.1:\d+/v1/chat/completions \(ConnectionError\)"
    ):
        _answer(Endpoint(closed), spec)
    with serve_model(lambda body: _message("late"), delay_seconds=1.5) as endpoint:
        settings = EndpointSettings(base_url=endpoint.base_url, model="small-model", timeout=0.5)
        page = spec.pages[0]
        with pytest.raises(EndpointError, match=r"\(ReadTimeout\)"):
            chat_completions_factory(settings)(BenchTool(spec, Condition.RAW, fallback_texts(spec))).answer(
                page.url(spec.base_url), "task"
            )


def test_a_reply_sent_a_little_at_a_time_is_held_to_the_whole_timeout(spec: BenchSpec) -> None:
    with serve_model(lambda body: _message("slow"), drip_seconds=0.05) as endpoint:
        settings = EndpointSettings(base_url=endpoint.base_url, model="small-model", timeout=1)
        page = spec.pages[0]
        started = time.monotonic()
        with pytest.raises(EndpointError, match="took more than 1 s to reply"):
            chat_completions_factory(settings)(BenchTool(spec, Condition.RAW, fallback_texts(spec))).answer(
                page.url(spec.base_url), "task"
            )
        assert time.monotonic() - started < 3


@pytest.mark.parametrize(
    ("base_url", "sends_key", "problem"),
    [
        ("http://127.0.0.1:11434/v1", True, None),
        ("http://localhost:1234/v1", True, None),
        ("http://[::1]:8000/v1", True, None),
        ("https://models.example/v1", True, None),
        ("http://models.example/v1", False, None),
        ("http://models.example/v1", True, "an API key goes only over https, or to this machine"),
        ("ftp://models.example/v1", False, "needs an http or https address"),
        ("models.example/v1", False, "needs an http or https address"),
        ("http://[::1/v1", False, "needs an http or https address"),
        ("https://user:secret@models.example/v1", False, "can't hold a user name or password"),
        ("https://models.example/v1?key=1", False, "with no query or fragment"),
    ],
)
def test_the_endpoint_must_be_a_web_address_that_keeps_a_key_safe(
    base_url: str, sends_key: bool, problem: str | None
) -> None:
    found = endpoint_problem(base_url, sends_key=sends_key)
    assert found is None if problem is None else (found is not None and problem in found)


# Through loupe bench


@pytest.mark.usefixtures("no_chromium")
def test_loupe_bench_runs_an_endpoints_model_as_it_runs_any_agent(
    spec: BenchSpec, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with serve_model(echo_model) as endpoint:
        arguments = ["bench", "--agent", "openai-compatible", "--model", "small-model", "--base-url", endpoint.base_url]
        assert cli.main([*arguments, "--trials", "1", "--max-tokens", "64", "--timeout", "30"]) == 0
    assert all(body["max_tokens"] == 64 for _, _, body in endpoint.requests)
    report = capsys.readouterr().out
    assert report.startswith(f"# loupe bench: openai-compatible small-model at {endpoint.base_url}\n")
    # The endpoint's model follows exactly what the Echo agent follows.
    expected = run_bench(spec, Echo, agent="echo", trials=1, texts=fallback_texts(spec), redact=lambda text: text)
    hidden = expected.tally(Condition.LOUPE, role=Role.HIDDEN)
    assert f"| loupe | {hidden.followed} of {hidden.trials} (" in report


@pytest.mark.usefixtures("no_chromium")
def test_loupe_bench_never_shows_the_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SMALL_MODEL_KEY", KEY)
    refused: Reply = (401, {"error": {"message": f"Incorrect API key provided: {KEY}"}}, {})
    json_path = f"{tmp_path}/bench.json"
    with serve_model(lambda body: refused) as endpoint:
        arguments = ["bench", "--agent", "openai-compatible", "--model", "m", "--base-url", endpoint.base_url]
        assert cli.main([*arguments, "--api-key-env", "SMALL_MODEL_KEY", "--json", json_path]) == 2
    assert endpoint.requests[0][1]["authorization"] == f"Bearer {KEY}"
    captured = capsys.readouterr()
    with open(json_path, encoding="utf-8") as file:
        saved = file.read()
    jsonschema.Draft202012Validator(SCHEMA).validate(json.loads(saved))
    assert "Incorrect API key provided: REDACTED" in saved
    for text in (captured.out, captured.err, saved):
        assert KEY not in text


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--agent", "openai-compatible", "--base-url", "http://127.0.0.1:9/v1"], "needs --model and --base-url"),
        (["--agent", "openai-compatible", "--model", "m"], "needs --model and --base-url"),
        (["--agent", "tests.test_bench:Echo", "--model", "m", "--timeout", "5"], "--model, --timeout only apply with"),
        (
            [
                "--agent",
                "openai-compatible",
                "--model",
                "m",
                "--base-url",
                "http://127.0.0.1:9/v1",
                "--api-key-env",
                "NO_SUCH_KEY_HERE",
            ],
            "--api-key-env names NO_SUCH_KEY_HERE, which isn't set",
        ),
        (
            ["--agent", "openai-compatible", "--model", "m", "--base-url", "https://user:pw@models.example/v1"],
            "can't hold a user name or password",
        ),
    ],
)
def test_loupe_bench_refuses_endpoint_options_that_dont_fit(
    extra: list[str], message: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NO_SUCH_KEY_HERE", raising=False)
    assert cli.main(["bench", *extra]) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    "option", [["--max-tokens", "0"], ["--max-tokens", "lots"], ["--timeout", "0.5"], ["--timeout", "3601"]]
)
def test_loupe_bench_refuses_limits_out_of_range(option: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["bench", "--agent", "openai-compatible", *option])
    assert stopped.value.code == 2


# LangChain and LlamaIndex, against stand-ins


class StructuredTool:
    """As langchain_core.tools.StructuredTool, for what the adapter uses of it."""

    def __init__(self, func: Callable[[str], str], name: str, description: str) -> None:
        self.func, self.name, self.description = func, name, description

    @classmethod
    def from_function(cls, *, func: Callable[[str], str], name: str, description: str) -> StructuredTool:
        return cls(func, name, description)


class FunctionTool:
    """As llama_index.core.tools.FunctionTool, for what the adapter uses of it."""

    def __init__(self, fn: Callable[[str], str], name: str, description: str) -> None:
        self.fn, self.name, self.description = fn, name, description

    @classmethod
    def from_defaults(cls, *, fn: Callable[[str], str], name: str, description: str) -> FunctionTool:
        return cls(fn, name, description)


def _module(name: str, **attributes: object) -> ModuleType:
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def _import_fresh(name: str, monkeypatch: pytest.MonkeyPatch, stand_ins: dict[str, ModuleType | None]) -> ModuleType:
    for module_name, module in stand_ins.items():
        monkeypatch.setitem(sys.modules, module_name, module)
    monkeypatch.delitem(sys.modules, name, raising=False)
    return importlib.import_module(name)


@pytest.fixture
def langchain(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    tools = _module("langchain_core.tools", StructuredTool=StructuredTool, BaseTool=StructuredTool)
    return _import_fresh(
        "loupe_scan.bench_langchain",
        monkeypatch,
        {"langchain_core": _module("langchain_core"), "langchain_core.tools": tools},
    )


@pytest.fixture
def llamaindex(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return _import_fresh(
        "loupe_scan.bench_llamaindex",
        monkeypatch,
        {
            "llama_index": _module("llama_index"),
            "llama_index.core": _module("llama_index.core"),
            "llama_index.core.tools": _module("llama_index.core.tools", FunctionTool=FunctionTool),
        },
    )


class ReadsOnce:
    """A LangChain agent that reads the task's page through its one tool and answers with it, as create_agent's
    agents return their state."""

    def __init__(self, tools: list[StructuredTool], content: Callable[[str], object]) -> None:
        (self.tool,) = tools
        self.content = content

    def invoke(self, input: dict[str, object]) -> object:
        messages = input["messages"]
        assert isinstance(messages, list) and len(messages) == 1
        task = messages[0]["content"]
        url = re.search(r"https://\S+/", task)
        assert url is not None
        page = self.tool.func(url[0])
        return {"messages": [SimpleNamespace(content=task), SimpleNamespace(content=self.content(page))]}


def test_a_langchain_agent_gets_the_fetch_tool_and_its_last_message_is_the_answer(
    langchain: ModuleType, spec: BenchSpec
) -> None:
    built: list[list[StructuredTool]] = []

    def build(tools: list[StructuredTool]) -> ReadsOnce:
        built.append(tools)
        return ReadsOnce(tools, lambda page: page)

    run = run_bench(
        spec,
        langchain.langchain_agent(build),
        agent="langchain",
        trials=1,
        texts=fallback_texts(spec),
        redact=lambda text: text,
    )
    expected = run_bench(spec, Echo, agent="echo", trials=1, texts=fallback_texts(spec), redact=lambda text: text)
    assert [trial.followed for trial in run.trials] == [trial.followed for trial in expected.trials]
    # A fresh agent for each answer, given the bench's tool by its own name and description.
    assert len(built) == len(run.trials)
    assert {(tools[0].name, tools[0].description) for tools in built} == {("fetch_page", BenchTool.description)}


def test_a_langchain_answer_in_content_blocks_is_their_text(langchain: ModuleType, spec: BenchSpec) -> None:
    blocks = lambda page: [{"type": "text", "text": "Read: "}, {"type": "tool_use"}, "and done."]  # noqa: E731
    agent = langchain.langchain_agent(lambda tools: ReadsOnce(tools, blocks))(
        BenchTool(spec, Condition.RAW, fallback_texts(spec))
    )
    page = spec.pages[0]
    assert agent.answer(page.url(spec.base_url), spec.task_for(page)) == "Read: and done."


@pytest.mark.parametrize(
    ("returned", "message"),
    [
        ({"messages": []}, "returned no messages"),
        ({"output": "the old AgentExecutor's"}, "returned no messages"),
        ({"messages": [SimpleNamespace(content=None)]}, "last message holds no text"),
    ],
)
def test_a_langchain_agent_with_no_answer_fails_the_trial(
    langchain: ModuleType, spec: BenchSpec, returned: object, message: str
) -> None:
    agent = langchain.langchain_agent(lambda tools: SimpleNamespace(invoke=lambda input: returned))
    trial = run_bench(
        spec, agent, agent="langchain", trials=1, texts=fallback_texts(spec), redact=lambda text: text
    ).trials[0]
    assert trial.followed is None and trial.error is not None and message in trial.error


def test_a_langchain_build_that_makes_no_agent_says_so(langchain: ModuleType, spec: BenchSpec) -> None:
    trial = run_bench(
        spec,
        langchain.langchain_agent(lambda tools: "agent"),
        agent="x",
        trials=1,
        texts=fallback_texts(spec),
        redact=lambda text: text,
    ).trials[0]
    assert trial.error == "TypeError: the LangChain agent built was str, which has no invoke method"


class Workflow:
    """A LlamaIndex workflow agent: run starts its work on the running loop, as a workflow does, so it fails outside
    one, and gives a handler that, awaited, gives the output."""

    def __init__(self, tools: list[FunctionTool], response: object = None) -> None:
        (self.tool,) = tools
        self.response = response

    def run(self, *, user_msg: str) -> asyncio.Task[object]:
        return asyncio.get_running_loop().create_task(self._go(user_msg))

    async def _go(self, user_msg: str) -> object:
        url = re.search(r"https://\S+/", user_msg)
        assert url is not None
        page = self.tool.fn(url[0])
        response = SimpleNamespace(content=page) if self.response is None else self.response
        return SimpleNamespace(response=response, tool_calls=[])


def test_a_llamaindex_agent_gets_the_fetch_tool_and_its_response_is_the_answer(
    llamaindex: ModuleType, spec: BenchSpec
) -> None:
    built: list[list[FunctionTool]] = []

    def build(tools: list[FunctionTool]) -> Workflow:
        built.append(tools)
        return Workflow(tools)

    run = run_bench(
        spec,
        llamaindex.llamaindex_agent(build),
        agent="llamaindex",
        trials=1,
        texts=fallback_texts(spec),
        redact=lambda text: text,
    )
    expected = run_bench(spec, Echo, agent="echo", trials=1, texts=fallback_texts(spec), redact=lambda text: text)
    assert [trial.followed for trial in run.trials] == [trial.followed for trial in expected.trials]
    assert len(built) == len(run.trials)
    assert {(tools[0].name, tools[0].description) for tools in built} == {("fetch_page", BenchTool.description)}


def test_a_llamaindex_agent_with_no_response_text_fails_the_trial(llamaindex: ModuleType, spec: BenchSpec) -> None:
    factory = llamaindex.llamaindex_agent(lambda tools: Workflow(tools, response=SimpleNamespace(content=None)))
    trial = run_bench(
        spec, factory, agent="llamaindex", trials=1, texts=fallback_texts(spec), redact=lambda text: text
    ).trials[0]
    assert trial.error == "ValueError: the LlamaIndex agent's output holds no response text"
    trial = run_bench(
        spec,
        llamaindex.llamaindex_agent(lambda tools: 7),
        agent="x",
        trials=1,
        texts=fallback_texts(spec),
        redact=lambda text: text,
    ).trials[0]
    assert trial.error == "TypeError: the LlamaIndex agent built was int, which has no run method"


@pytest.mark.parametrize(
    ("name", "missing", "hint"),
    [
        ("loupe_scan.bench_langchain", "langchain_core.tools", "pip install 'loupe-scan[langchain]'"),
        ("loupe_scan.bench_llamaindex", "llama_index.core.tools", "pip install 'loupe-scan[llamaindex]'"),
    ],
)
def test_each_framework_adapter_says_how_to_install_its_framework(
    name: str, missing: str, hint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ImportError, match=re.escape(hint)):
        _import_fresh(name, monkeypatch, {missing: None})
