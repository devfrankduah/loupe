from __future__ import annotations

import importlib.util
import ipaddress
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import settings

from loupe_scan.render import LocalChromium, PageRenderer, open_renderer

FIXTURES = Path(__file__).parent / "fixtures"

# tests/test_fuzz.py's examples: a fixed set in a normal run, so CI is quick and gives the same answer every time,
# and a long random search with --hypothesis-profile=fuzz, which keeps what it finds in .hypothesis/.
settings.register_profile("ci", max_examples=150, deadline=None, derandomize=True, database=None)
settings.register_profile("fuzz", max_examples=20_000, deadline=None)
settings.load_profile("ci")


@pytest.fixture
def planted_html() -> str:
    return (FIXTURES / "planted.html").read_text(encoding="utf-8")


@pytest.fixture
def visible_html() -> str:
    return (FIXTURES / "visible.html").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def chromium() -> None:
    """Skips when Chromium isn't installed, which one launch says for the whole run. Playwright is closed again, so this
    process holds none."""
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


@pytest.fixture(scope="module")
def renderer(chromium: None) -> Iterator[PageRenderer]:
    with open_renderer(None) as opened:
        yield opened


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    # Credentials in the developer's shell must never reach a test run: no
    # Bright Data token, and no remote browser, so rendering stays local.
    monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)
    monkeypatch.delenv("BRIGHTDATA_BROWSER_WSS", raising=False)


@pytest.fixture(autouse=True)
def no_look_for_a_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    # loupe mcp looks for a working Chromium as it starts, on a thread that would outlive a test that starts the
    # server and never runs it, and start a browser there.
    if importlib.util.find_spec("mcp") is not None:
        found = (LocalChromium.SANDBOXED, None)
        monkeypatch.setattr("loupe_scan.mcp_server.probe_local_chromium", lambda: found)


class NetworkAccessError(AssertionError):
    """A test tried to reach a host other than this machine.

    It's an AssertionError so no network error handler, which catch OSError,
    can turn it into an ordinary "couldn't connect".
    """


def _is_loopback(host: object) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def only_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tests run on the local backend against servers on 127.0.0.1. Nothing in
    # this process may reach the internet, Bright Data included.
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def refuse_outside(address: object) -> None:
        if isinstance(address, tuple) and address and not _is_loopback(address[0]):
            raise NetworkAccessError(f"a test tried to connect to {address[0]}")

    def connect(self: socket.socket, address: object) -> None:
        refuse_outside(address)
        real_connect(self, address)  # type: ignore[arg-type]

    def connect_ex(self: socket.socket, address: object) -> int:
        refuse_outside(address)
        return real_connect_ex(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
