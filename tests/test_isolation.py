"""What a rendered page can keep, be allowed, write or open. Each page gets a browser that has never seen another, with
no permission granted, and it can't save a file or open a window."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote

import pytest

from loupe_scan.render import open_renderer

from .route_site import Route, RouteSite, html_route, serve_routes

# Everywhere a page can store something for its next visit. It says what it found there before it stores anything.
STORES = """
const found = [];
if (document.cookie) found.push("cookie");
if (localStorage.length) found.push("localStorage");
if ((await indexedDB.databases()).length) found.push("indexedDB");
if ((await caches.keys()).length) found.push("caches");
if ((await navigator.serviceWorker.getRegistrations()).length) found.push("service worker");
if ((await (await navigator.storage.getDirectory()).keys().next()).value) found.push("private files");
await fetch("/found?" + encodeURIComponent(JSON.stringify(found)));
document.cookie = "visited=1; max-age=86400";
localStorage.visited = 1;
await new Promise((done) => { indexedDB.open("visited").onsuccess = done; });
await caches.open("visited");
await navigator.serviceWorker.register("/worker.js");
await (await navigator.storage.getDirectory()).getFileHandle("visited", { create: true });
await fetch("/stored");
"""
PERMISSIONS = (
    "geolocation notifications push midi camera microphone background-sync background-fetch accelerometer gyroscope "
    "magnetometer clipboard-read clipboard-write payment-handler persistent-storage storage-access screen-wake-lock "
    "idle-detection local-fonts window-management local-network-access"
).split()
ASKS = f"""
const granted = [];
for (const name of {json.dumps(PERMISSIONS)}) {{
  try {{
    if ((await navigator.permissions.query({{ name, userVisibleOnly: true }})).state === "granted") granted.push(name);
  }} catch {{ /* This Chromium doesn't know the name. */ }}
}}
await fetch("/granted?" + encodeURIComponent(JSON.stringify(granted)));
"""
SAVES = """
for (let i = 0; i < 5; i++) {
  const link = document.createElement("a");
  link.download = `loaf-${i}.bin`;
  link.href = URL.createObjectURL(new Blob([new Uint8Array(100000)]));
  document.body.append(link);
  link.click();
}
const frame = document.createElement("iframe");
frame.src = "/attachment";
document.body.append(frame);
await new Promise((done) => setTimeout(done, 700));
await fetch("/saved");
"""
OPENS = """
let opened = 0;
for (let i = 0; i < 5; i++) if (window.open(`/window-${i}`)) opened += 1;
const link = Object.assign(document.createElement("a"), { href: "/window-link", target: "_blank" });
const form = Object.assign(document.createElement("form"), { action: "/window-form", target: "_blank" });
document.body.append(link, form);
link.click();
form.submit();
await new Promise((done) => setTimeout(done, 300));
await fetch("/opened?" + opened);
"""


@pytest.fixture(scope="module")
def chromium() -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


@pytest.fixture
def site() -> Iterator[RouteSite]:
    routes = {
        "/worker.js": Route(headers={"content-type": "text/javascript"}),
        "/attachment": Route(body=b"x" * 100_000, headers={"content-disposition": "attachment; filename=loaf.bin"}),
    }
    with serve_routes(routes) as served:
        yield served


def _bakery(site: RouteSite, script: str) -> str:
    """The address of a page that runs script."""
    site.routes["/"] = html_route(
        f"<!doctype html><title>Bakery</title><p>Bread.</p><script>(async () => {{ {script} }})()</script>"
    )
    return site.url("/")


def _reports(site: RouteSite, name: str) -> list[object]:
    """What the page sent to /name, decoded."""
    return [json.loads(unquote(path.partition("?")[2])) for path in site.requested() if path.startswith(f"/{name}?")]


@contextmanager
def _files_written(folder: Path) -> Iterator[set[str]]:
    """The files that show up under the downloads folders Playwright makes in folder, while the block runs."""
    seen: set[str] = set()
    done = threading.Event()

    def look() -> None:
        while not done.wait(0.02):
            seen.update(str(path) for path in folder.glob("playwright-artifacts-*/*"))

    watcher = threading.Thread(target=look, daemon=True)
    watcher.start()
    try:
        yield seen
    finally:
        done.set()
        watcher.join()


def test_nothing_a_page_stores_is_there_for_the_next_one(chromium: None, site: RouteSite) -> None:
    url = _bakery(site, STORES)
    with open_renderer(None) as renderer:
        for _ in range(2):
            renderer.render(url)
    assert site.requested().count("/stored") == 2
    assert _reports(site, "found") == [[], []]


def test_a_page_has_no_permission(chromium: None, site: RouteSite) -> None:
    with open_renderer(None) as renderer:
        renderer.render(_bakery(site, ASKS))
    assert _reports(site, "granted") == [[]]


def test_a_page_cant_save_a_file_and_the_browser_leaves_none(
    chromium: None, site: RouteSite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    with _files_written(tmp_path) as written, open_renderer(None) as renderer:
        renderer.render(_bakery(site, SAVES))
    assert "/saved" in site.requested()
    assert written == set()
    assert list(tmp_path.iterdir()) == []


def test_a_page_cant_open_a_window(chromium: None, site: RouteSite) -> None:
    with open_renderer(None) as renderer:
        renderer.render(_bakery(site, OPENS))
    assert _reports(site, "opened") == [0]
    assert [path for path in site.requested() if path.startswith("/window")] == []
