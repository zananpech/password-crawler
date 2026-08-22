import argparse
import asyncio
import base64
import os
import re
import urllib.parse
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

from playwright.async_api import Browser, Page, Response, async_playwright
from rapidocr_onnxruntime import RapidOCR

# Password regex format: VISUALPING{16 hex characters}
PASSWORD_REGEX_STR = r"VISUALPING\{[0-9a-fA-F]{16}\}"
PASSWORD_REGEX = re.compile(PASSWORD_REGEX_STR)
PASSWORD_REGEX_BYTES = re.compile(rb"VISUALPING\{[0-9a-fA-F]{16}\}")

TARGET_PASSWORDS_COUNT = 9
DEFAULT_START_URL = "http://54.214.7.161/"
DEFAULT_MAX_WORKERS = 5
DEFAULT_PAGINATION_DEPTH = 10

PAGINATION_KEY_REGEX = re.compile(r"^(page|p|pg|paged|page_id|page_no|page_num)$", re.IGNORECASE)
PAGINATION_PATH_REGEX = re.compile(r"/(?:page|pages|p)/(\d+)(?:/|$)", re.IGNORECASE)

CSS_URL_REGEX = re.compile(r'url\(\s*[\'"]?([^\'")]+)[\'"]?\s*\)', re.IGNORECASE)
SOURCEMAP_REGEX = re.compile(r'(?:sourceMappingURL|sourceURL)=\s*(\S+)', re.IGNORECASE)
BASE64_PATTERN = re.compile(r'[A-Za-z0-9+/=]{20,}')

_ocr_engine: Optional[RapidOCR] = None


def get_ocr_engine() -> Optional[RapidOCR]:
    """Lazy initialize RapidOCR engine singleton."""
    global _ocr_engine
    if _ocr_engine is None:
        try:
            _ocr_engine = RapidOCR()
        except Exception as e:
            print(f"[Warning] Failed to initialize RapidOCR engine: {e}")
            _ocr_engine = None
    return _ocr_engine


def _extract_text_from_image_bytes_ocr(image_bytes: bytes) -> str:
    """Extract text from raw image bytes synchronously using RapidOCR."""
    if not image_bytes:
        return ""
    try:
        
        engine = get_ocr_engine()
        if not engine:
            print("[Warning] OCR engine not initialized")
            return ""
        result, _ = engine(image_bytes)
        lines = [line[1] for line in result if len(line) > 1 and line[1]]
        return ("\n".join(lines) or "") 

    
    except Exception as e:
        print(f"[Warning] Failed to extract text from image bytes: {e}")
        return ""

def _extract_hidden_text_from_image_bytes_(image_bytes: bytes) -> str:
    """Extract hidden text from raw image bytes synchronously using RapidOCR."""
    if not image_bytes:
        return ""
    try:
        
        cleaned_bytes = image_bytes.replace(b'\x00', b'')
        decoded_text = cleaned_bytes.decode('ascii', errors='ignore')
        return decoded_text

    except Exception as e:
        print(f"[Warning] Failed to extract text from image bytes: {e}")
        return ""


async def _extract_text_from_image_bytes_ocr_async(image_bytes: bytes) -> str:
    """Offload CPU-bound image OCR to a worker thread."""
    return await asyncio.to_thread(_extract_text_from_image_bytes_ocr, image_bytes)



def is_within_pagination_depth(url: str, max_depth: int = DEFAULT_PAGINATION_DEPTH) -> bool:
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
    """Load environment variables from a .env file."""
    if not os.path.isfile(filepath):
        return

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    if (val.startswith('"') and val.endswith('"')) or (
                        val.startswith("'") and val.endswith("'")
                    ):
                        val = val[1:-1]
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
        or path.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp"))
    ):
        return "Image"
    if (
        "font" in ct
        or rt == "font"
        or path.endswith((".woff", ".woff2", ".ttf", ".otf", ".eot"))
    ):
        return "Font"
    if (
        "javascript" in ct
        or rt == "script"
        or path.endswith((".js", ".mjs", ".ts", ".map"))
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
    if "wasm" in ct or path.endswith(".wasm"):
        return "WebAssembly"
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


def get_decoded_variants(text: str) -> List[str]:
    """Extract URL-decoded and Base64-decoded variants of a string."""
    variants = [text]

    try:
        unquoted = urllib.parse.unquote(text)
        if unquoted != text:
            variants.append(unquoted)
    except Exception:
        pass

    for match in BASE64_PATTERN.finditer(text):
        candidate = match.group(0)
        try:
            decoded = base64.b64decode(candidate).decode("utf-8", errors="ignore")
            if decoded:
                variants.append(decoded)
        except Exception:
            pass

    return variants


class PasswordCrawler:
    """Async Playwright crawler equipped with full-stack inspection and parallel contexts."""

    def __init__(
        self,
        start_url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        max_workers: int = DEFAULT_MAX_WORKERS,
        pagination_depth: int = DEFAULT_PAGINATION_DEPTH,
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
        self.passwords: Dict[str, Tuple[str, str]] = {}
        self.lock = asyncio.Lock()
        self.found_all_event = asyncio.Event()
        self.page_count = 0
        self.active_workers = 0

    async def _record_password(self, password: str, source_type: str, location: str) -> None:
        """Thread-safe recording of a discovered password."""
        async with self.lock:
            if password not in self.passwords:
                self.passwords[password] = (source_type, location)
                print(
                    f"\n[+] Found password ({len(self.passwords)}/{TARGET_PASSWORDS_COUNT}): "
                    f"{password} [{source_type}] @ {location}\n"
                )
                if len(self.passwords) >= TARGET_PASSWORDS_COUNT:
                    self.found_all_event.set()

    async def _inspect_content(self, content_str: str, source_type: str, location: str) -> None:
        """Extract matching passwords from string payloads and decoded variants."""
        if not content_str:
            return

        for variant in get_decoded_variants(content_str):
            for match in PASSWORD_REGEX.finditer(variant):
                pwd = match.group(0)
                await self._record_password(pwd, source_type, location)

    async def _inspect_bytes(self, raw_bytes: bytes, source_type: str, location: str) -> None:
        """Extract matching passwords directly from raw byte buffers."""
        if not raw_bytes:
            return
        for match in PASSWORD_REGEX_BYTES.finditer(raw_bytes):
            pwd = match.group(0).decode("utf-8", errors="ignore")
            await self._record_password(pwd, source_type, location)

    async def _extract_embedded_asset_urls(self, text_content: str, base_url: str) -> None:
        """Extract secondary asset links from CSS url() and source map declarations."""
        for match in CSS_URL_REGEX.finditer(text_content):
            raw_url = match.group(1).strip()
            if not raw_url.startswith("data:"):
                await self._enqueue_url(raw_url, base_url)

        for match in SOURCEMAP_REGEX.finditer(text_content):
            map_url = match.group(1).strip()
            if not map_url.startswith("data:"):
                await self._enqueue_url(map_url, base_url)

    async def _enqueue_url(self, raw_url: str, base_url: str) -> None:
        """Normalize and enqueue in-scope unvisited URLs within pagination depth."""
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


    async def _handle_response(self, response: Response) -> None:
        """Intercept and inspect network responses."""
        url = response.url
        try:
            content_type = response.headers.get("content-type", "")
            resource_type = response.request.resource_type
            source_type = classify_source_type(content_type, resource_type, url)


            # Response headers — scan every header including set-cookie
            for header_name, header_val in response.headers.items():
                header_text = f"{header_name}: {header_val}"
                await self._inspect_content(header_text, "Network Response Header", url)
                # Also inspect cookie values in isolation for clarity
                if header_name.lower() == "set-cookie":
                    await self._inspect_content(header_val, "Set-Cookie", url)

            # Response body
            try:
                body_bytes = await response.body()
                await self._inspect_bytes(body_bytes, source_type, url)

                body_text = body_bytes.decode("utf-8", errors="replace")
                await self._inspect_content(body_text, source_type, url)

                if source_type in ("CSS", "JavaScript", "HTML"):
                    await self._extract_embedded_asset_urls(body_text, url)

                    # Follow source map references in JS files
                    if source_type == "JavaScript":
                        for match in SOURCEMAP_REGEX.finditer(body_text):
                            map_ref = match.group(1).strip()
                            if not map_ref.startswith("data:"):
                                await self._enqueue_url(map_ref, url)

                # Perform OCR on image assets
                if source_type == "Image":
                    ocr_text = await _extract_text_from_image_bytes_ocr_async(body_bytes)
                    print("OCR Text:", ocr_text, url)
                    if ocr_text:
                        await self._inspect_content(ocr_text, "Image (OCR)", url)
                    hidden_text = _extract_hidden_text_from_image_bytes_(body_bytes)
                    # print("Hidden Text:", hidden_text, url)
                    if hidden_text:
                        await self._inspect_content(hidden_text, "Image (Hidden)", url)
            except Exception:
                pass

        except Exception:
            pass
    async def _handle_websocket(self, ws) -> None:
        """Intercept WebSocket connections and inspect all frames."""
        ws_url = ws.url

        async def on_frame_sent(payload: str) -> None:
            try:
                await self._inspect_content(payload, "WebSocket Sent", ws_url)
            except Exception:
                pass

        async def on_frame_received(payload: str) -> None:
            try:
                await self._inspect_content(payload, "WebSocket Received", ws_url)
            except Exception:
                pass

        ws.on("framesent", lambda event: asyncio.create_task(on_frame_sent(event.payload if hasattr(event, 'payload') else str(event))))
        ws.on("framereceived", lambda event: asyncio.create_task(on_frame_received(event.payload if hasattr(event, 'payload') else str(event))))

    async def _inspect_extended_page_state(self, page: Page, current_url: str) -> None:
        """Inspect computed styles, attributes, Shadow DOM, and window globals."""
        try:
            data = await page.evaluate(
                """() => {
                    const results = {
                        pseudoAndAttrs: [],
                        shadowDom: [],
                        globals: []
                    };

                    // 1. ::before, ::after pseudo-elements and data-* attributes
                    document.querySelectorAll('*').forEach(el => {
                        const before = window.getComputedStyle(el, '::before').getPropertyValue('content');
                        const after = window.getComputedStyle(el, '::after').getPropertyValue('content');
                        if (before && before !== 'none') results.pseudoAndAttrs.push(before);
                        if (after && after !== 'none') results.pseudoAndAttrs.push(after);

                        for (const attr of el.attributes) {
                            results.pseudoAndAttrs.push(`${attr.name}="${attr.value}"`);
                        }
                    });

                    // 2. Shadow DOM trees
                    function traverseShadow(root) {
                        root.querySelectorAll('*').forEach(el => {
                            if (el.shadowRoot) {
                                results.shadowDom.push(el.shadowRoot.innerHTML);
                                traverseShadow(el.shadowRoot);
                            }
                        });
                    }
                    traverseShadow(document.body);

                    // 3. Custom window properties
                    for (const key of Object.getOwnPropertyNames(window)) {
                        try {
                            const val = window[key];
                            if (typeof val === 'string' || (typeof val === 'object' && val !== null)) {
                                results.globals.push(`${key}: ${JSON.stringify(val)}`);
                            }
                        } catch (e) {}
                    }

                    return results;
                }"""
            )

            if data:
                for text in data.get("pseudoAndAttrs", []):
                    await self._inspect_content(text, "CSS Pseudo/Attributes", current_url)
                for text in data.get("shadowDom", []):
                    await self._inspect_content(text, "Shadow DOM", current_url)
                for text in data.get("globals", []):
                    await self._inspect_content(text, "Window Global", current_url)

        except Exception:
            pass

        # Check all child frame contents
        for frame in page.frames:
            try:
                frame_html = await frame.content()
                await self._inspect_content(frame_html, "Iframe HTML", frame.url or current_url)
            except Exception:
                pass

    async def _inspect_storage(self, page: Page, current_url: str) -> None:
        """Inspect LocalStorage, SessionStorage, Cache API, IndexedDB, and Service Workers."""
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

                    // LocalStorage
                    try {
                        for (let i = 0; i < localStorage.length; i++) {
                            const k = localStorage.key(i);
                            if (k !== null) results.local.push([k, localStorage.getItem(k) || '']);
                        }
                    } catch (e) {}

                    // SessionStorage
                    try {
                        for (let i = 0; i < sessionStorage.length; i++) {
                            const k = sessionStorage.key(i);
                            if (k !== null) results.session.push([k, sessionStorage.getItem(k) || '']);
                        }
                    } catch (e) {}

                    // Cache Storage API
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

                    // IndexedDB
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

                    // Service Workers
                    try {
                        if ('serviceWorker' in navigator) {
                            const registrations = await navigator.serviceWorker.getRegistrations();
                            for (const reg of registrations) {
                                const swUrls = [];
                                if (reg.active && reg.active.scriptURL) swUrls.push(reg.active.scriptURL);
                                if (reg.installing && reg.installing.scriptURL) swUrls.push(reg.installing.scriptURL);
                                if (reg.waiting && reg.waiting.scriptURL) swUrls.push(reg.waiting.scriptURL);
                                results.serviceWorkers.push({ scope: reg.scope, scripts: swUrls });
                                for (const u of swUrls) results.discoveredUrls.push(u);
                            }
                        }
                    } catch (e) {}

                    return results;
                }"""
            )

            if storage_data:
                for key, val in storage_data.get("local", []):
                    print(f"[+] Local Storage: {key}={val}")
                    await self._inspect_content(f"{key}={val}", "Local Storage", current_url)

                for key, val in storage_data.get("session", []):
                    print(f"[+] Session Storage: {key}={val}")
                    await self._inspect_content(f"{key}={val}", "Session Storage", current_url)

                for entry in storage_data.get("cache", []):
                    print(f"[+] Cache Storage: {entry}")
                    await self._inspect_content(
                        entry.get("text", ""),
                        f"Cache Storage ({entry.get('cacheName')})",
                        entry.get("url", current_url),
                    )

                for entry in storage_data.get("indexedDB", []):
                    print(f"[+] IndexedDB: {entry}")
                    await self._inspect_content(
                        entry.get("data", ""),
                        f"IndexedDB ({entry.get('dbName')}->{entry.get('storeName')})",
                        current_url,
                    )

                for entry in storage_data.get("serviceWorkers", []):
                    print(f"[+] Service Worker: {entry}")
                    for script_url in entry.get("scripts", []):
                        await self._inspect_content(
                            script_url, "Service Worker", entry.get("scope", current_url)
                        )

                for disc_url in storage_data.get("discoveredUrls", []):
                    print(f"[+] Discovered URL: {disc_url}")
                    await self._enqueue_url(disc_url, current_url)

            # Context Cookies
            try:
                cookies = await page.context.cookies([current_url])
                for cookie in cookies:
                    cookie_text = f"{cookie.get('name', '')}={cookie.get('value', '')}"
                    print(f"[+] Cookie: {cookie_text}")
                    await self._inspect_content(cookie_text, "Cookie", current_url)
            except Exception:
                pass

        except Exception:
            pass

    async def _interact_with_page(self, page: Page) -> None:
        """Trigger UI interactions (expanding accordions, tabs, scrolling) to reveal hidden content."""
        try:
            # 1. Expand all <details> elements
            await page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true);")

            # 2. Scroll to bottom for lazy loading
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight);")
            await page.wait_for_timeout(200)

            # 3. Hover over tooltips and popovers
            hover_targets = await page.locator(
                "[data-tooltip], [data-toggle], [title], .tooltip, .hover-target"
            ).all()
            for target in hover_targets[:5]:
                try:
                    if await target.is_visible():
                        await target.hover(timeout=500)
                        await page.wait_for_timeout(50)
                except Exception:
                    continue

            # 4. Click tabs, buttons, and custom clickable nodes
            clickable_selector = (
                "button, [role='button'], [role='tab'], summary, "
                "input[type='checkbox'], input[type='radio'], "
                "[onclick], a[href^='javascript:'], a[href='#'], .accordion, .tab"
            )
            elements = await page.locator(clickable_selector).all()
            if len(elements) > 0:
                print(f'clickable elements length:  {len(elements)}', f'url {page.url}')
            for el in elements[:15]:
                try:
                    if await el.is_visible():
                        await el.click(timeout=800, no_wait_after=True)
                        await page.wait_for_timeout(100)
                except Exception:
                    continue

        except Exception:
            pass

    async def _discover_resources_from_dom(self, page: Page, current_url: str) -> None:
        """Extract all referenced DOM resources and link targets."""
        try:
            discovered_urls = await page.evaluate(
                """() => {
                    const urls = new Set();
                    document.querySelectorAll('a[href], link[href], area[href]').forEach(el => {
                        const href = el.getAttribute('href');
                        if (href) urls.add(href);
                    });
                    document.querySelectorAll(
                        'script[src], img[src], iframe[src], source[src], embed[src], video[src], audio[src], track[src], object[data]'
                    ).forEach(el => {
                        const src = el.getAttribute('src') || el.getAttribute('data');
                        if (src) urls.add(src);
                    });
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

    async def _worker(self, worker_id: int, browser: Browser) -> None:
        """Worker loop processing URLs from the shared queue in isolated contexts."""
        load_env_file()
        username = self.username or os.getenv("CRAWLER_USERNAME")
        password = self.password or os.getenv("CRAWLER_PASSWORD")
        http_credentials = {"username": username, "password": password} if username and password else None

        # Give each worker an isolated context to execute concurrently without lock contention
        context = await browser.new_context(
            http_credentials=http_credentials,
            ignore_https_errors=True,
        )

        # Context hooks for canvas, workers, and background script interception
        await context.add_init_script(
            """(() => {
                const wrapCanvas = (proto) => {
                    const origFill = proto.fillText;
                    proto.fillText = function(text, ...args) {
                        if (text) console.log('CANVAS_TEXT: ' + text);
                        return origFill.apply(this, [text, ...args]);
                    };
                    const origStroke = proto.strokeText;
                    proto.strokeText = function(text, ...args) {
                        if (text) console.log('CANVAS_TEXT: ' + text);
                        return origStroke.apply(this, [text, ...args]);
                    };
                };
                if (window.CanvasRenderingContext2D) wrapCanvas(CanvasRenderingContext2D.prototype);

                const OrigWorker = window.Worker;
                window.Worker = function(scriptURL, options) {
                    console.log('INTERCEPT_WORKER: ' + scriptURL);
                    return new OrigWorker(scriptURL, options);
                };
            })();"""
        )

        page = await context.new_page()
        page.on("response", self._handle_response)
        page.on("websocket", self._handle_websocket)
        page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
        page.on(
            "console",
            lambda msg: asyncio.create_task(
                self._inspect_content(msg.text, "Console Log", page.url)
            ),
        )

        while not self.found_all_event.is_set():
            try:
                try:
                    url = await asyncio.wait_for(self.queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    # Only terminate if the queue is empty AND no other worker is currently processing a page
                    async with self.lock:
                        if self.queue.empty() and self.active_workers == 0:
                            break
                    continue

                async with self.lock:
                    if url in self.visited or self.found_all_event.is_set():
                        self.queue.task_done()
                        continue
                    self.visited.add(url)
                    self.page_count += 1
                    page_count = self.page_count
                    self.active_workers += 1

                try:
                    print(f"[*] Total: {page_count} | Worker: {worker_id} | Visiting: {url}")
                    resp = await page.goto(url, wait_until="load", timeout=15000)

                    try:
                        await page.wait_for_load_state("networkidle", timeout=1000)
                    except Exception:
                        pass

                    content_type = resp.headers.get("content-type", "") if resp else ""
                    if "text/html" in content_type or not content_type:
                        # 1. Initial DOM check
                        try:
                            page_content = await page.content()
                            await self._inspect_content(page_content, "HTML", url)
                        except Exception:
                            pass

                        # 2. Trigger user interactions
                        await self._interact_with_page(page)

                        # 3. Comprehensive page state checks
                        await self._inspect_extended_page_state(page, url)
                        await self._inspect_storage(page, url)
                        await self._discover_resources_from_dom(page, url)

                except Exception:
                    pass
                finally:
                    async with self.lock:
                        self.active_workers -= 1
                    self.queue.task_done()

            except asyncio.CancelledError:
                break
            except Exception:
                pass

        await page.close()
        await context.close()

    async def crawl(self) -> None:
        """Run the crawler concurrently until completion or finding all 8 target passwords."""
        load_env_file()

        engine = get_ocr_engine()
        print(f"[*] Starting crawler on: {self.start_url}")
        print(f"[*] Max concurrent workers: {self.max_workers}")
        print(f"[*] Pagination depth limit: {self.pagination_depth}")
        print(f"[*] OCR Model Status: {'RapidOCR Active (Threaded)' if engine else 'Disabled'}")
        print(f"[*] Target password count: {TARGET_PASSWORDS_COUNT}")

        await self._enqueue_url(self.start_url, self.start_url)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.headless)

            workers = [
                asyncio.create_task(self._worker(i, browser))
                for i in range(self.max_workers)
            ]

            done_event = asyncio.Event()

            async def wait_for_queue_completion() -> None:
                await self.queue.join()
                done_event.set()

            queue_task = asyncio.create_task(wait_for_queue_completion())
            found_task = asyncio.create_task(self.found_all_event.wait())

            done, pending = await asyncio.wait(
                [queue_task, found_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in pending:
                task.cancel()

            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

            await browser.close()

        self._print_results()

    def _print_results(self) -> None:
        """Print final crawl output."""
        print("\n" + "=" * 60)
        print("Crawl Results:\n")

        for idx, (pwd, (src_type, src_loc)) in enumerate(self.passwords.items(), start=1):
            print(f"{idx}. {pwd}")
            print(f"   Source Type: {src_type}")
            print(f"   Source Location: {src_loc}\n")

        total = len(self.passwords)
        print(f"Total Passwords Found: {total}/{TARGET_PASSWORDS_COUNT}")
        if total >= TARGET_PASSWORDS_COUNT:
            print("Status: SUCCESS (All target passwords recovered)")
        else:
            print("Status: INCOMPLETE")
        print("=" * 60 + "\n")


def main() -> None:
    """CLI entrypoint."""
    load_env_file()

    parser = argparse.ArgumentParser(description="Full-Spectrum Concurrent Password Crawler")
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
        "--pagination-depth",
        type=int,
        default=int(os.getenv("PAGINATION_DEPTH", str(DEFAULT_PAGINATION_DEPTH))),
        help="Max pagination depth allowed (default: 5)",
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
        pagination_depth=args.pagination_depth,
        headless=not args.headed,
    )
    asyncio.run(crawler.crawl())


if __name__ == "__main__":
    main()