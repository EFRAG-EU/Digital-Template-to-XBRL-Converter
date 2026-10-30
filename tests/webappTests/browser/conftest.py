"""Browser tests: the web app served for real, driven through Chromium by
Playwright, so the pages' JavaScript (download polling, spinners, toggles) runs.

The server runs on a thread in the test process rather than a forked one, so a
``monkeypatch`` on Arelle reaches the conversion the page triggers. The whole
directory is skipped when Playwright or its Chromium build isn't installed
(``python -m playwright install chromium``).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from werkzeug.serving import make_server

from mireport import template_versions

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from flask import Flask
    from playwright.sync_api import Browser, FilePayload, Locator, Page

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    collect_ignore_glob = ["test_*.py"]
else:
    with sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            collect_ignore_glob = ["test_*.py"]

SAMPLE_XLSX = (
    Path(__file__).parents[3]
    / "digital-templates"
    / "VSME-Digital-Template-Sample-1.3.0.xlsx"
)

# Conversion runs inside the results page request, Arelle and all.
CONVERSION_TIMEOUT_MS = 60_000
DOWNLOAD_BUTTONS = ("Download viewer", "Download XBRL Report", "Download xBRL-JSON")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """The browser tests run only on their own (``pytest tests/webappTests/browser``,
    a CI job of its own): beside other tests, whose conversions fight for the CPU,
    their clicks time out, so they are deselected. On their own, each server (a
    module's, or a results layout's) gets an xdist worker, so they run side by
    side while the tests on each share one Chromium, server and Arelle. First,
    so the marks are there when xdist reads them."""
    browserDir = Path(__file__).parent
    browser = [item for item in items if browserDir in item.path.parents]
    if len(browser) < len(items):
        config.hook.pytest_deselected(items=browser)
        items[:] = [item for item in items if browserDir not in item.path.parents]
        return
    for item in browser:
        callspec = getattr(item, "callspec", None)
        # test_live_page's server, one per results layout, is a group of its own.
        layout = callspec.params.get("backgroundUrl") if callspec else None
        group = f"browser-{item.path.stem}" + (f"-{layout}" if layout else "")
        item.add_marker(pytest.mark.xdist_group(group))


@pytest.fixture(scope="session")
def serve() -> Iterator[Callable[[Flask], str]]:
    """``serve(app)`` -> the base URL of ``app`` served on a free local port."""
    servers = []

    def _serve(app: Flask) -> str:
        server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield _serve
    for server in servers:
        server.shutdown()


@pytest.fixture(scope="session", autouse=True)
def converterTemplateVersion() -> Iterator[None]:
    """Templates are checked against the converter's own version, installed
    migration tool or not, so the sample converts cleanly everywhere."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            template_versions, "migrationTargetTemplateVersion", lambda: None
        )
        yield


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, serve, app) -> dict:
    """pytest-playwright's ``page``: our app, downloads accepted."""
    return {**browser_context_args, "base_url": serve(app), "accept_downloads": True}


def _uploadAndConvert(page: Page, workbook: Path | FilePayload = SAMPLE_XLSX) -> None:
    """Upload ``workbook`` on the home page and wait for its results page."""
    page.goto("/")
    page.set_input_files("#file", workbook)
    page.check("#terms")
    page.get_by_role("button", name="Upload & Convert Digital Template").click(
        no_wait_after=True
    )
    # The results page comes back once the whole conversion is done.
    page.get_by_role("heading", name="Conversion Results").wait_for(
        timeout=CONVERSION_TIMEOUT_MS
    )
    # The heading shows before the page's click handlers are added, on
    # DOMContentLoaded; a click before then would just follow the link.
    page.wait_for_load_state("domcontentloaded")


@pytest.fixture(scope="session")
def uploadAndConvert() -> Callable[..., None]:
    """``uploadAndConvert(page, workbook=sample)``: upload on the home page and
    wait for the results page. ``workbook`` is a path or a Playwright file
    payload."""
    return _uploadAndConvert


def _expectDownloads(
    where: Page | Locator,
    *,
    enabled: bool,
    names: Iterable[str] = DOWNLOAD_BUTTONS,
) -> None:
    for name in names:
        link = expect(where.get_by_role("link", name=name))
        if enabled:
            link.not_to_have_attribute("aria-disabled", "true")
        else:
            link.to_have_attribute("aria-disabled", "true")


@pytest.fixture(scope="session")
def expectDownloads() -> Callable[..., None]:
    """``expectDownloads(where, enabled=..., names=report downloads)``: every
    one of the named download buttons on the page, or in a row of it, is
    enabled, or every one is disabled."""
    return _expectDownloads


@pytest.fixture(scope="module")
def convertedPage(browser: Browser, browser_context_args) -> Iterator[Page]:
    """The results page of one real conversion of the sample workbook, Arelle
    validation included, shared by the tests of a module."""
    context = browser.new_context(**browser_context_args)
    page = context.new_page()
    _uploadAndConvert(page)
    yield page
    context.close()
