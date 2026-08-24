import asyncio
import contextlib
import logging
import os
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Response,
    async_playwright,
)

from .ocr import extract_hidden_ascii, get_ocr_engine, ocr_image_bytes
from .parsers import (
    PASSWORD_REGEX_BYTES,
    classify_source_type,
    find_asset_links,
    find_passwords,
    is_within_pagination_depth,
    normalize_url,
    safe_filename,
    url_hostname,
)
from .scripts import (
    COLLECT_STORAGE,
    DISCOVER_DOM_URLS,
    EXPAND_DETAILS,
    INIT_SCRIPT_HOOKS,
    SCROLL_TO_BOTTOM,
)
from .utils import write_asset

logger = logging.getLogger("crawler")

ASSET_LINK_SOURCE_TYPES = ("CSS", "JavaScript", "HTML")
OUTPUT_DIRS = {"JavaScript": "js", "CSS": "css", "Image": "img"}
HTML_WITH_COMMENTS_DIR = "html"

PAGE_LOAD_TIMEOUT_MS = 15_000
NETWORK_IDLE_TIMEOUT_MS = 1_000
POST_INTERACTION_SETTLE_MS = 200
HOVER_SETTLE_MS = 50
CLICK_SETTLE_MS = 100
HOVER_TIMEOUT_MS = 500
CLICK_TIMEOUT_MS = 800
HOVER_LIMIT = 5
CLICK_LIMIT = 15
BG_TASK_DRAIN_TIMEOUT_S = 5.0


class Finding(NamedTuple):
    """Where and how a password was recovered."""
    source_type: str
    location: str


@dataclass
class PasswordCrawler:
    """Async Playwright crawler that inspects every layer of a site."""

    start_url: str
    username: Optional[str] = None
    password: Optional[str] = None
    max_workers: int = 5
    pagination_depth: int = 10
    headless: bool = True
    log_file_path: Optional[str] = None
    target_count: int = 9

    allowed_host: str = field(init=False)
    queue: asyncio.Queue[str] = field(init=False, default_factory=asyncio.Queue)
    seen: set[str] = field(init=False, default_factory=set)
    passwords: dict[str, Finding] = field(init=False, default_factory=dict)
    found_all_event: asyncio.Event = field(init=False, default_factory=asyncio.Event)
    _bg_tasks: set[asyncio.Task] = field(init=False, default_factory=set)
    page_count: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        self.max_workers = max(1, self.max_workers)
        self.target_count = max(1, self.target_count)
        self.allowed_host = url_hostname(self.start_url)
        if not self.allowed_host:
            raise ValueError(f"Invalid start URL: {self.start_url!r}")

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_task_done)
        return task

    def _bg_task_done(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.debug(f"Background task failed: {exc}")

    def _record_password(self, password: str, source_type: str, location: str) -> None:
        if password in self.passwords:
            return
        self.passwords[password] = Finding(source_type, location)
        logger.info(
            f"[+] Found password ({len(self.passwords)}/{self.target_count}): "
            f"{password} [{source_type}] @ {location}"
        )
        if len(self.passwords) >= self.target_count:
            self.found_all_event.set()

    def _inspect_content(self, content: str, source_type: str, location: str) -> None:
        if not content:
            return
        for pwd in find_passwords(content):
            self._record_password(pwd, source_type, location)

    def _inspect_bytes(self, data: bytes, source_type: str, location: str) -> None:
        if not data:
            return
        for match in PASSWORD_REGEX_BYTES.finditer(data):
            self._record_password(
                match.group(0).decode("utf-8", errors="ignore"), source_type, location
            )

    async def _enqueue_url(self, raw_url: str, base_url: str) -> None:
        url = normalize_url(raw_url, base_url)
        if url is None or url_hostname(url) != self.allowed_host:
            return
        if not is_within_pagination_depth(url, self.pagination_depth):
            return
        if url not in self.seen:
            self.seen.add(url)
            await self.queue.put(url)

    async def _handle_response(self, response: Response) -> None:
        url = response.url
        try:
            source_type = classify_source_type(
                response.headers.get("content-type", ""),
                response.request.resource_type,
                url,
            )

            for name, value in response.headers.items():
                self._inspect_content(f"{name}: {value}", "Response Header", url)

            try:
                body_bytes = await response.body()
            except Exception:
                return

            await self._inspect_body(body_bytes, source_type, url)

        except Exception as e:
            logger.debug(f"Error handling response for {url}: {e}")

    async def _inspect_body(
        self, body_bytes: bytes, source_type: str, url: str
    ) -> None:
        self._inspect_bytes(body_bytes, source_type, url)

        if b"\x00" in body_bytes:
            self._inspect_bytes(body_bytes.replace(b"\x00", b""), source_type, url)

        body_text = body_bytes.decode("utf-8", errors="replace")
        self._inspect_content(body_text, source_type, url)

        if source_type in ASSET_LINK_SOURCE_TYPES:
            for raw_url in find_asset_links(body_text):
                await self._enqueue_url(raw_url, url)

        if source_type in OUTPUT_DIRS:
            write_asset(OUTPUT_DIRS[source_type], safe_filename(url), body_bytes)

        if source_type == "Image":
            await self._inspect_image(body_bytes, url)

    async def _inspect_image(self, image_bytes: bytes, url: str) -> None:
        ocr_text = await asyncio.to_thread(ocr_image_bytes, image_bytes)
        if ocr_text:
            logger.info(f"OCR Text: {ocr_text} {url}")
            self._inspect_content(ocr_text, "Image (OCR)", url)

        hidden_text = extract_hidden_ascii(image_bytes)
        if hidden_text:
            self._inspect_content(hidden_text, "Image (Hidden)", url)

    async def _inspect_storage(self, page: Page, current_url: str) -> None:
        try:
            data = await page.evaluate(COLLECT_STORAGE)
        except Exception as e:
            logger.debug(f"Storage inspection failed for {current_url}: {e}")
            return

        for key, val in data.get("local", []):
            self._inspect_content(f"{key}={val}", "Local Storage", current_url)
        for key, val in data.get("session", []):
            self._inspect_content(f"{key}={val}", "Session Storage", current_url)
        for entry in data.get("cache", []):
            self._inspect_content(
                entry.get("text", ""),
                f"Cache Storage ({entry.get('cacheName')})",
                entry.get("url", current_url),
            )
        for entry in data.get("indexedDB", []):
            self._inspect_content(
                entry.get("data", ""),
                f"IndexedDB ({entry.get('dbName')}->{entry.get('storeName')})",
                current_url,
            )
        for entry in data.get("serviceWorkers", []):
            for script_url in entry.get("scripts", []):
                self._inspect_content(
                    script_url, "Service Worker", entry.get("scope", current_url)
                )
        for disc_url in data.get("discoveredUrls", []):
            await self._enqueue_url(disc_url, current_url)

        try:
            for cookie in await page.context.cookies([current_url]):
                self._inspect_content(
                    f"{cookie.get('name', '')}={cookie.get('value', '')}",
                    "Cookie",
                    current_url,
                )
        except Exception as e:
            logger.debug(f"Cookie inspection failed for {current_url}: {e}")

    async def _interact_with_page(self, page: Page) -> None:
        try:
            await page.evaluate(EXPAND_DETAILS)
            await page.evaluate(SCROLL_TO_BOTTOM)
            await page.wait_for_timeout(POST_INTERACTION_SETTLE_MS)
            await self._hover_targets(page)
            await self._click_targets(page)
        except Exception as e:
            logger.debug(f"Page interaction failed on {page.url}: {e}")

    async def _hover_targets(self, page: Page) -> None:
        selector = "[data-tooltip], [data-toggle], [data-widget], [title], .tooltip, .hover-target"
        for target in (await page.locator(selector).all())[:HOVER_LIMIT]:
            try:
                if await target.is_visible():
                    await target.hover(timeout=HOVER_TIMEOUT_MS)
                    await page.wait_for_timeout(HOVER_SETTLE_MS)
            except Exception:
                continue

    async def _click_targets(self, page: Page) -> None:
        selector = (
            "button, [role='button'], [role='tab'], summary, "
            "input[type='checkbox'], input[type='radio'], "
            "[onclick], a[href^='javascript:'], a[href='#'], .accordion, .tab"
        )
        elements = await page.locator(selector).all()
        for el in elements[:CLICK_LIMIT]:
            try:
                if await el.is_visible():
                    await el.click(timeout=CLICK_TIMEOUT_MS, no_wait_after=True)
                    await page.wait_for_timeout(CLICK_SETTLE_MS)
            except Exception:
                continue

    async def _discover_resources_from_dom(self, page: Page, current_url: str) -> None:
        try:
            urls = await page.evaluate(DISCOVER_DOM_URLS)
        except Exception as e:
            logger.debug(f"DOM discovery failed for {current_url}: {e}")
            return
        for raw_url in urls:
            await self._enqueue_url(raw_url, current_url)

    def _http_credentials(self) -> Optional[dict]:
        username = self.username or os.getenv("CRAWLER_USERNAME")
        password = self.password or os.getenv("CRAWLER_PASSWORD")
        return (
            {"username": username, "password": password}
            if username and password
            else None
        )

    async def _new_context(self, browser: Browser) -> BrowserContext:
        context = await browser.new_context(
            http_credentials=self._http_credentials(), ignore_https_errors=True
        )
        await context.add_init_script(INIT_SCRIPT_HOOKS)
        return context

    async def _visit(self, page: Page, url: str) -> int:
        resp = await page.goto(url, wait_until="load", timeout=PAGE_LOAD_TIMEOUT_MS)
        status_code = resp.status if resp else 0
        with contextlib.suppress(Exception):
            await page.wait_for_load_state(
                "networkidle", timeout=NETWORK_IDLE_TIMEOUT_MS
            )

        content_type = (resp.headers.get("content-type", "") if resp else "").lower()
        if content_type and "text/html" not in content_type:
            return status_code

        page_content = await page.content()
        self._inspect_content(page_content, "HTML", url)

        await self._interact_with_page(page)

        page_content = await page.content()
        self._inspect_content(page_content, "HTML (post-interaction)", url)

        await self._inspect_storage(page, url)
        await self._discover_resources_from_dom(page, url)
        
        return status_code

    async def _worker(self, worker_id: int, browser: Browser) -> None:
        context = await self._new_context(browser)
        page = await context.new_page()

        context.on("response", lambda r: self._spawn(self._handle_response(r)))
        page.on("dialog", lambda dialog: self._spawn(dialog.accept()))
        page.on(
            "console",
            lambda msg: self._inspect_content(msg.text, "Console Log", page.url),
        )
        page.on(
            "pageerror",
            lambda err: self._inspect_content(str(err), "Page Error", page.url),
        )

        try:
            while not self.found_all_event.is_set():
                url = await self.queue.get()
                try:
                    if self.found_all_event.is_set():
                        continue
                    self.page_count += 1
                    status_code = await self._visit(page, url)
                    logger.info(f"Total:{self.page_count} Worker:{worker_id} URL:{url} Status:{status_code}")
                except Exception as e:
                    logger.info(f"Total:{self.page_count} Worker:{worker_id} URL:{url} Status:ERROR")
                    logger.error(f"[-] Error visiting {url}: {e}")
                finally:
                    self.queue.task_done()
        finally:
            with contextlib.suppress(Exception):
                await page.close()
            with contextlib.suppress(Exception):
                await context.close()

    async def crawl(self) -> dict[str, Finding]:
        engine = get_ocr_engine()
        logger.info(f"[*] Starting crawler on: {self.start_url}")
        logger.info(f"[*] Max concurrent workers: {self.max_workers}")
        logger.info(f"[*] Pagination depth limit: {self.pagination_depth}")
        logger.info(
            f"[*] OCR: {'RapidOCR active (threaded)' if engine else 'disabled'}"
        )
        logger.info(f"[*] Target password count: {self.target_count}")
        if self.log_file_path:
            logger.info(f"[*] Log file: {self.log_file_path}")

        await self._enqueue_url(self.start_url, self.start_url)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.headless)
            try:
                workers = [
                    asyncio.create_task(self._worker(i, browser))
                    for i in range(self.max_workers)
                ]

                _, pending = await asyncio.wait(
                    {
                        asyncio.create_task(self.queue.join()),
                        asyncio.create_task(self.found_all_event.wait()),
                    },
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()

                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)

                if self._bg_tasks:
                    await asyncio.wait(self._bg_tasks, timeout=BG_TASK_DRAIN_TIMEOUT_S)
            finally:
                await browser.close()

        self._print_results()
        return self.passwords

    def _print_results(self) -> None:
        logger.info("=" * 60)
        logger.info("Crawl Results:")
        for idx, (pwd, finding) in enumerate(self.passwords.items(), start=1):
            logger.info(f"{idx}. {pwd}")
            logger.info(f"   Source Type: {finding.source_type}")
            logger.info(f"   Source Location: {finding.location}")

        total = len(self.passwords)
        status = (
            "SUCCESS (all target passwords recovered)"
            if total >= self.target_count
            else "INCOMPLETE"
        )
        logger.info(f"Total Passwords Found: {total}/{self.target_count}")
        logger.info(f"Status: {status}")
        if self.log_file_path:
            logger.info(f"Logs saved to: {self.log_file_path}")
        logger.info("=" * 60)
