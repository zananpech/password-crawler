import argparse
import asyncio
import os
import re
from typing import Dict, Optional, Set, Tuple
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

from playwright.async_api import BrowserContext, Page, Request, Response, async_playwright

# Password regex format: VISUALPING{16 hex characters}
PASSWORD_REGEX_STR = r"VISUALPING\{[0-9a-fA-F]{16}\}"
PASSWORD_REGEX = re.compile(PASSWORD_REGEX_STR)
PASSWORD_REGEX_BYTES = re.compile(rb"VISUALPING\{[0-9a-fA-F]{16}\}")

TARGET_PASSWORDS_COUNT = 8
DEFAULT_START_URL = "http://54.214.7.161/"
DEFAULT_MAX_WORKERS = 5
PAGINATION_DEPTH = 5

PAGINATION_KEY_REGEX = re.compile(r"^(page|p|pg|paged|page_id|page_no|page_num)$", re.IGNORECASE)
PAGINATION_PATH_REGEX = re.compile(r"/(?:page|pages|p)/(\d+)(?:/|$)", re.IGNORECASE)


def is_within_pagination_depth(url: str, max_depth: int = PAGINATION_DEPTH) -> bool:
    """Check if the URL pagination depth is within the allowed limit."""
    parsed = urlparse(url)

    # 1. Check query parameters (e.g. ?page=99, ?p=10)
    if parsed.query:
        query_params = parse_qs(parsed.query)
        for key, values in query_params.items():
            if PAGINATION_KEY_REGEX.match(key):
                for val in values:
                    if val.isdigit() and int(val) > max_depth:
                        return False

    # 2. Check path segments (e.g. /page/6/)
    path_match = PAGINATION_PATH_REGEX.search(parsed.path)
    if path_match:
        if int(path_match.group(1)) > max_depth:
            return False

    return True


def load_env_file(filepath: str = ".env") -> None:
    """Load environment variables from a .env file using only standard library."""
    if not os.path.isfile(filepath):
        return

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                # Skip comments and empty lines
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    # Strip wrapping quotes if present
                    if (val.startswith('"') and val.endswith('"')) or (
                        val.startswith("'") and val.endswith("'")
                    ):
                        val = val[1:-1]
                    # Do not overwrite already set environment variables
                    if key and key not in os.environ:
                        os.environ[key] = val
    except Exception as e:
        print(f"[Warning] Failed to parse .env file: {e}")


def classify_source_type(content_type: str, resource_type: str, url: str) -> str:
    """Classify the source type based on content-type, resource type, and URL extension."""
    ct = content_type.lower()
    rt = resource_type.lower()
    path = urlparse(url).path.lower()

    if (
        "image" in ct
        or rt == "image"
        or path.endswith(
            (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp")
        )
    ):
        return "Image"
    if (
        "javascript" in ct
        or rt == "script"
        or path.endswith((".js", ".mjs", ".ts"))
    ):
        return "JavaScript"
    if "text/css" in ct or rt == "stylesheet" or path.endswith(".css"):
        return "CSS"
    if "application/json" in ct or path.endswith(".json") or (rt == "fetch" and "json" in ct):
        return "JSON"
    if "xml" in ct or path.endswith(".xml"):
        return "XML"
    if "text/plain" in ct or path.endswith((".txt", ".log")):
        return "Text"
    if "text/html" in ct or rt == "document" or path.endswith((".html", ".htm")):
        return "HTML"
    if rt in ("xhr", "fetch"):
        return "Network Response"

    return "Other"


def normalize_url(url: str, base_url: str) -> Optional[str]:
    """Resolve and normalize a URL against a base URL, stripping fragments."""
    try:
        joined = urljoin(base_url, url)
        defragged, _ = urldefrag(joined)
        parsed = urlparse(defragged)
        if parsed.scheme not in ("http", "https"):
            return None
        return defragged
    except Exception:
        return None


class PasswordCrawler:
    """Lightweight async Playwright crawler."""

    def __init__(
        self,
        start_url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        max_workers: int = DEFAULT_MAX_WORKERS,
        pagination_depth: int = PAGINATION_DEPTH,
        headless: bool = True,
    ) -> None:
        self.start_url = start_url
        self.username = username
        self.password = password
        self.max_workers = max_workers
        self.pagination_depth = pagination_depth
        self.headless = headless

        parsed_start = urlparse(start_url)
        self.allowed_netloc = parsed_start.netloc

        # State tracking
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.enqueued: Set[str] = set()
        self.visited: Set[str] = set()
        self.passwords: Dict[str, Tuple[str, str]] = {}  # password -> (source_type, source_location)
        self.lock = asyncio.Lock()
        self.found_all_event = asyncio.Event()
        self.page_count = 0

    async def _record_password(self, password: str, source_type: str, location: str) -> None:
        """Thread-safe recording of a discovered password."""
        async with self.lock:
            if password not in self.passwords:
                self.passwords[password] = (source_type, location)
                print(f"[+] Found password ({len(self.passwords)}/{TARGET_PASSWORDS_COUNT}): {password} [{source_type}] @ {location}")
                if len(self.passwords) >= TARGET_PASSWORDS_COUNT:
                    self.found_all_event.set()

    async def _inspect_content(self, content_str: str, source_type: str, location: str) -> None:
        """Extract matching passwords from decoded text content."""
        for match in PASSWORD_REGEX.finditer(content_str):
            pwd = match.group(0)
            await self._record_password(pwd, source_type, location)

    async def _inspect_bytes(self, raw_bytes: bytes, source_type: str, location: str) -> None:
        """Extract matching passwords from raw bytes."""
        for match in PASSWORD_REGEX_BYTES.finditer(raw_bytes):
            pwd = match.group(0).decode("utf-8", errors="ignore")
            await self._record_password(pwd, source_type, location)

    async def _handle_request(self, request: Request) -> None:
        """Intercept and inspect network requests."""
        url = request.url
        try:
            content_type = request.headers.get("content-type", "")
            resource_type = request.resource_type
            source_type = classify_source_type(content_type, resource_type, url)

            # 1. Inspect request headers
            for header_name, header_val in request.headers.items():
                header_text = f"{header_name}: {header_val}"
                await self._inspect_content(header_text, "Network Request", url)

            # 2. Inspect request body (post_data)
            try:
                post_bytes = request.post_data_buffer
                if post_bytes:
                    await self._inspect_bytes(post_bytes, "Network Request", url)
                    try:
                        post_text = post_bytes.decode("utf-8", errors="replace")
                        await self._inspect_content(post_text, source_type, url)
                    except Exception:
                        pass
                elif request.post_data:
                    await self._inspect_content(request.post_data, source_type, url)
            except Exception:
                pass

        except Exception:
            pass

    async def _handle_response(self, response: Response) -> None:
        """Intercept and inspect network responses."""
        url = response.url
        try:
            content_type = response.headers.get("content-type", "")
            resource_type = response.request.resource_type
            source_type = classify_source_type(content_type, resource_type, url)

            # 1. Inspect response headers
            for header_name, header_val in response.headers.items():
                header_text = f"{header_name}: {header_val}"
                await self._inspect_content(header_text, "Network Response", url)

            # 2. Inspect response body
            try:
                body_bytes = await response.body()
                # Inspect raw bytes (effective for images and binaries)
                await self._inspect_bytes(body_bytes, source_type, url)

                # Inspect decoded text (for HTML, JS, CSS, JSON, etc.)
                try:
                    body_text = body_bytes.decode("utf-8", errors="replace")
                    await self._inspect_content(body_text, source_type, url)
                except Exception:
                    pass
            except Exception:
                # Some responses (e.g. redirects or aborted streams) may not have a body
                pass

        except Exception:
            pass

    async def _inspect_storage(self, page: Page, current_url: str) -> None:
        """Inspect client-side storage (localStorage, sessionStorage, cookies, Cache, IndexedDB, Service Workers)."""
        try:
            storage_data = await page.evaluate(
                """async () => {
                    const results = {
                        local: [],
                        session: [],
                        cache: [],
                        indexedDB: [],
                        serviceWorkers: [],
                        discoveredUrls: []
                    };

                    // 1. Local Storage
                    try {
                        for (let i = 0; i < localStorage.length; i++) {
                            const key = localStorage.key(i);
                            if (key !== null) results.local.push([key, localStorage.getItem(key) || '']);
                        }
                    } catch (e) {}

                    // 2. Session Storage
                    try {
                        for (let i = 0; i < sessionStorage.length; i++) {
                            const key = sessionStorage.key(i);
                            if (key !== null) results.session.push([key, sessionStorage.getItem(key) || '']);
                        }
                    } catch (e) {}

                    // 3. Cache Storage API
                    try {
                        if ('caches' in window) {
                            const cacheKeys = await caches.keys();
                            for (const cacheName of cacheKeys) {
                                const cache = await caches.open(cacheName);
                                const requests = await cache.keys();
                                for (const req of requests) {
                                    results.discoveredUrls.push(req.url);
                                    try {
                                        const resp = await cache.match(req);
                                        if (resp) {
                                            const text = await resp.text();
                                            results.cache.push({ url: req.url, cacheName, text });
                                        }
                                    } catch (err) {}
                                }
                            }
                        }
                    } catch (e) {}

                    // 4. IndexedDB
                    try {
                        if ('indexedDB' in window && indexedDB.databases) {
                            const dbs = await indexedDB.databases();
                            for (const dbInfo of dbs) {
                                if (!dbInfo.name) continue;
                                await new Promise((resolve) => {
                                    const req = indexedDB.open(dbInfo.name, dbInfo.version);
                                    req.onsuccess = () => {
                                        const db = req.result;
                                        try {
                                            const storeNames = Array.from(db.objectStoreNames);
                                            if (storeNames.length === 0) {
                                                db.close();
                                                resolve();
                                                return;
                                            }
                                            let completed = 0;
                                            for (const sName of storeNames) {
                                                try {
                                                    const tx = db.transaction(sName, 'readonly');
                                                    const store = tx.objectStore(sName);
                                                    const allReq = store.getAll();
                                                    allReq.onsuccess = () => {
                                                        try {
                                                            results.indexedDB.push({
                                                                dbName: dbInfo.name,
                                                                storeName: sName,
                                                                data: JSON.stringify(allReq.result)
                                                            });
                                                        } catch (e) {}
                                                        completed++;
                                                        if (completed === storeNames.length) {
                                                            db.close();
                                                            resolve();
                                                        }
                                                    };
                                                    allReq.onerror = () => {
                                                        completed++;
                                                        if (completed === storeNames.length) {
                                                            db.close();
                                                            resolve();
                                                        }
                                                    };
                                                } catch (e) {
                                                    completed++;
                                                    if (completed === storeNames.length) {
                                                        db.close();
                                                        resolve();
                                                    }
                                                }
                                            }
                                        } catch (e) {
                                            db.close();
                                            resolve();
                                        }
                                    };
                                    req.onerror = () => resolve();
                                    req.onblocked = () => resolve();
                                });
                            }
                        }
                    } catch (e) {}

                    // 5. Service Workers
                    try {
                        if ('serviceWorker' in navigator) {
                            const registrations = await navigator.serviceWorker.getRegistrations();
                            for (const reg of registrations) {
                                const swUrls = [];
                                if (reg.active && reg.active.scriptURL) swUrls.push(reg.active.scriptURL);
                                if (reg.installing && reg.installing.scriptURL) swUrls.push(reg.installing.scriptURL);
                                if (reg.waiting && reg.waiting.scriptURL) swUrls.push(reg.waiting.scriptURL);
                                results.serviceWorkers.push({
                                    scope: reg.scope,
                                    scripts: swUrls
                                });
                                for (const u of swUrls) {
                                    results.discoveredUrls.push(u);
                                }
                            }
                        }
                    } catch (e) {}

                    return results;
                }"""
            )

            if storage_data:
                # 1. Local Storage
                for key, val in storage_data.get("local", []):
                    entry_text = f"{key}={val}"
                    await self._inspect_content(entry_text, "Local Storage", current_url)

                # 2. Session Storage
                for key, val in storage_data.get("session", []):
                    entry_text = f"{key}={val}"
                    await self._inspect_content(entry_text, "Session Storage", current_url)

                # 3. Cache Storage
                for cache_entry in storage_data.get("cache", []):
                    cache_url = cache_entry.get("url", current_url)
                    cache_text = cache_entry.get("text", "")
                    await self._inspect_content(cache_text, "Cache", cache_url)

                # 4. IndexedDB
                for idb_entry in storage_data.get("indexedDB", []):
                    idb_data = idb_entry.get("data", "")
                    await self._inspect_content(idb_data, "IndexedDB", current_url)

                # 5. Service Workers
                for sw_entry in storage_data.get("serviceWorkers", []):
                    scope = sw_entry.get("scope", current_url)
                    for script_url in sw_entry.get("scripts", []):
                        await self._inspect_content(script_url, "Service Worker", scope)

                # Enqueue any new URLs discovered in cache or service workers
                for disc_url in storage_data.get("discoveredUrls", []):
                    await self._enqueue_url(disc_url, current_url)

            # 6. Cookies
            try:
                cookies = await page.context.cookies([current_url])
                for cookie in cookies:
                    cookie_text = f"{cookie.get('name', '')}={cookie.get('value', '')}"
                    await self._inspect_content(cookie_text, "Cookie", current_url)
            except Exception:
                pass

        except Exception:
            pass

    async def _enqueue_url(self, raw_url: str, base_url: str) -> None:
        """Normalize and enqueue a URL if it is in-scope, within pagination depth, and unvisited."""
        norm_url = normalize_url(raw_url, base_url)
        if not norm_url:
            return

        parsed = urlparse(norm_url)
        if parsed.netloc != self.allowed_netloc:
            return

        if not is_within_pagination_depth(norm_url, self.pagination_depth):
            return

        async with self.lock:
            if norm_url not in self.enqueued and norm_url not in self.visited:
                self.enqueued.add(norm_url)
                await self.queue.put(norm_url)

    async def _discover_resources_from_dom(self, page: Page, current_url: str) -> None:
        """Extract links and referenced resources from DOM elements."""
        try:
            discovered_urls = await page.evaluate(
                """() => {
                    const urls = new Set();
                    // Links and anchors
                    document.querySelectorAll('a[href], link[href], area[href]').forEach(el => {
                        const href = el.getAttribute('href');
                        if (href) urls.add(href);
                    });
                    // Embedded scripts, images, media, iframes
                    document.querySelectorAll('script[src], img[src], iframe[src], source[src], embed[src], video[src], audio[src]').forEach(el => {
                        const src = el.getAttribute('src');
                        if (src) urls.add(src);
                    });
                    // Forms
                    document.querySelectorAll('form[action]').forEach(el => {
                        const action = el.getAttribute('action');
                        if (action) urls.add(action);
                    });
                    return Array.from(urls);
                }"""
            )

            for raw_url in discovered_urls:
                await self._enqueue_url(raw_url, current_url)

        except Exception:
            pass

    async def _worker(self, worker_id: int, context: BrowserContext) -> None:
        """Worker task processing URLs from the queue."""
        page = await context.new_page()
        page.on("request", self._handle_request)
        page.on("response", self._handle_response)

        while not self.found_all_event.is_set():
            try:
                try:
                    url = await asyncio.wait_for(self.queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    async with self.lock:
                        if self.queue.empty():
                            break
                    continue

                async with self.lock:
                    self.page_count += 1
                    page_count = self.page_count

                    if url in self.visited or self.found_all_event.is_set():
                        self.queue.task_done()
                        continue
                    self.visited.add(url)

                try:
                    # Navigate and wait for DOM load
                    resp = await page.goto(url, wait_until="load", timeout=15000)

                    # Give async scripts a short moment to dispatch dynamic network requests
                    try:
                        await page.wait_for_load_state("networkidle", timeout=1000)
                    except Exception:
                        pass

                    print(f"[*] Total: {page_count} | Worker: {worker_id} | Processing: {url}")

                    # Extract rendered DOM content and discover links if HTML
                    content_type = resp.headers.get("content-type", "") if resp else ""
                    if "text/html" in content_type or not content_type:
                        try:
                            page_content = await page.content()
                            await self._inspect_content(page_content, "HTML", url)
                        except Exception:
                            pass

                        # Inspect client-side storage
                        await self._inspect_storage(page, url)

                        # Discover links from DOM
                        await self._discover_resources_from_dom(page, url)

                except Exception:
                    pass
                finally:
                    self.queue.task_done()

            except asyncio.CancelledError:
                break
            except Exception:
                pass

        await page.close()

    async def crawl(self) -> None:
        """Run the crawler until completion or finding all 8 passwords."""
        load_env_file()

        # Check credentials
        username = self.username or os.getenv("CRAWLER_USERNAME")
        password = self.password or os.getenv("CRAWLER_PASSWORD")

        http_credentials = None
        if username and password:
            http_credentials = {"username": username, "password": password}
        else:
            print("[Warning] No CRAWLER_USERNAME / CRAWLER_PASSWORD provided. Crawling unauthenticated.")

        print(f"[*] Starting crawler on: {self.start_url}")
        print(f"[*] Max workers: {self.max_workers}")
        print(f"[*] Pagination depth limit: {self.pagination_depth}")
        print(f"[*] Target passwords: {TARGET_PASSWORDS_COUNT}")

        # Enqueue initial start URL
        await self._enqueue_url(self.start_url, self.start_url)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.headless)
            context = await browser.new_context(
                http_credentials=http_credentials,
                ignore_https_errors=True,
            )

            # Start worker tasks
            workers = [
                asyncio.create_task(self._worker(i, context))
                for i in range(self.max_workers)
            ]

            # Monitor queue completion and found_all event
            done_event = asyncio.Event()

            async def wait_for_queue_completion() -> None:
                await self.queue.join()
                done_event.set()

            queue_task = asyncio.create_task(wait_for_queue_completion())
            found_task = asyncio.create_task(self.found_all_event.wait())

            # Wait for either all passwords found or queue finished
            done, pending = await asyncio.wait(
                [queue_task, found_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in pending:
                task.cancel()

            # Signal and cancel workers
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

            await context.close()
            await browser.close()

        self._print_results()

    def _print_results(self) -> None:
        """Print the formatted password crawl results."""
        print("\n" + "=" * 50)
        print("Found passwords:\n")

        for idx, (pwd, (src_type, src_loc)) in enumerate(self.passwords.items(), start=1):
            print(f"{idx}. {pwd}")
            print(f"   Source Type: {src_type}")
            print(f"   Source Location: {src_loc}\n")

        total = len(self.passwords)
        print(f"Total unique passwords: {total}/{TARGET_PASSWORDS_COUNT}")
        if total >= TARGET_PASSWORDS_COUNT:
            print("Status: SUCCESS")
        else:
            print("Status: INCOMPLETE")
        print("=" * 50 + "\n")


def main() -> None:
    """CLI entrypoint."""
    load_env_file()

    parser = argparse.ArgumentParser(description="Lightweight Playwright Password Crawler")
    parser.add_argument(
        "--url",
        default=os.getenv("CRAWLER_START_URL", DEFAULT_START_URL),
        help="Start URL for the crawler",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("MAX_WORKERS", str(DEFAULT_MAX_WORKERS))),
        help="Number of concurrent workers (default: 5)",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run browser in headed mode (default: headless)",
    )

    args = parser.parse_args()

    crawler = PasswordCrawler(
        start_url=args.url,
        max_workers=args.workers,
        pagination_depth=int(os.getenv("PAGINATION_DEPTH", str(PAGINATION_DEPTH))),
        headless=not args.headed,
    )
    asyncio.run(crawler.crawl())


if __name__ == "__main__":
    main()

