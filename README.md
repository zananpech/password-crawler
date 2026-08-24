# Lightweight Playwright Password Crawler

A lightweight, concurrent Python web crawler using Playwright, managed by `uv`, designed to discover and retrieve hidden passwords (`VISUALPING{[0-9a-fA-F]{16}}`) across HTML pages, scripts, stylesheets, images, and network requests.

---

## Features

- **HTTP Basic Authentication**: Built-in Playwright authentication context (`http_credentials`) loaded securely from environment variables.
- **Async Concurrency**: Up to 5 concurrent async workers (configurable via `MAX_WORKERS` or `--workers`) operating over an `asyncio.Queue`.
- **Pagination Depth Limiting**: Configurable `PAGINATION_DEPTH = 10` (via constant or `PAGINATION_DEPTH` env variable) to prevent crawling infinite pagination loops (e.g. `?page=99`, `/page/100`).
- **Comprehensive Logging**: Streams timestamped logs to console stdout and persists a timestamped `.log` file in the `logs/` directory (`logs/crawl_YYYYMMDD_HHMMSS.log`). Configurable via `--log-level` and `--log-dir`.
- **Full-Spectrum Inspection**:
  - Intercepts network response bodies (both decoded text and raw byte streams).
  - Performs image OCR (`rapidocr-onnxruntime` PaddleOCR ONNX models with `asyncio.to_thread` thread-pool offloading) on intercepted image responses and rendered `<img>` DOM elements.
  - Inspects network request headers and payload data.
  - Inspects client-side storage (`localStorage`, `sessionStorage`, `cookies`, `Cache Storage`, `IndexedDB`, and `Service Workers`).
  - Inspects HTTP response headers and Set-Cookie values.
  - Inspects rendered HTML DOM contents.
- **Resource Discovery**: Discovers both HTML hyperlinks (`<a href>`) and embedded sub-resources (`<script src>`, `<img src>`, `<link href>`, `<iframe src>`, `<form action>`).
- **Zero Heavy Crawling Frameworks**: Pure Python standard library + Playwright managed with `uv`.
- **Graceful Termination**: Exits immediately when all target passwords are found or when all reachable links are crawled.

---

## Setup with `uv`

### 1. Prerequisites

Ensure [`uv`](https://docs.astral.sh/uv/) is installed on your system.

### 2. Install Dependencies & Playwright Browser

```bash
uv sync
uv run playwright install chromium
```

---

## Authentication Configuration

Create a `.env` file from the provided `.env.example`:

```bash
cp .env.example .env
```

Edit `.env` with your challenge credentials:

```text
CRAWLER_USERNAME=your_actual_username
CRAWLER_PASSWORD=your_actual_password
```

_(Alternatively, export `CRAWLER_USERNAME` and `CRAWLER_PASSWORD` into your system environment)._

---

## Running the Crawler

Run the crawler with:

```bash
uv run python crawler.py
```

### Optional Arguments

```bash
# Custom start URL:
uv run python crawler.py --url http://54.214.7.161/

# Custom worker count (e.g. 3 workers):
uv run python crawler.py --workers 3

# Run in headed mode (view browser windows):
uv run python crawler.py --headed

# Custom log level (DEBUG, INFO, WARNING, ERROR):
uv run python crawler.py --log-level DEBUG

# Custom log directory:
uv run python crawler.py --log-dir ./my_logs
```

---

## Expected Output Format

When complete, the crawler outputs:

```text
Found passwords:

1. VISUALPING{...}
   Source Type: JavaScript
   Source Location: http://54.214.7.161/static/app.js

2. VISUALPING{...}
   Source Type: HTML
   Source Location: http://54.214.7.161/page.html

...

Total unique passwords: 8/8
Status: SUCCESS
```

---

## Architecture & Resource Discovery Explanation

### How Non-HTML Resources Are Discovered and Inspected

1. **Network Response Interception (`page.on("response", ...)`)**:
   Playwright's `response` event listener intercepts every network request triggered by the browser. As pages load, external scripts, stylesheets, API calls, and media assets are captured automatically.
   - **Response Headers**: Inspected for passwords placed in custom HTTP headers.
   - **Raw Byte Stream**: Scanned via byte-level regex `PASSWORD_REGEX_BYTES` to detect strings embedded in binary media (such as PNG/JPEG metadata or chunks).
   - **Decoded Text**: Scanned via standard regex for text-based payloads (HTML, JS, CSS, JSON, XML).

2. **DOM-Level Sub-Resource Extraction**:
   In addition to standard `<a>` anchors, the crawler executes in-page DOM evaluation to extract paths from `link[href]`, `script[src]`, `img[src]`, `iframe[src]`, and `form[action]`. These URLs are resolved, filtered to same-origin, deduplicated against `visited`/`enqueued` sets, and added to the queue for direct inspection.

3. **Source Type Classification**:
