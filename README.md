# Lightweight Playwright Password Crawler

A lightweight, concurrent Python web crawler using Playwright, managed by `uv`, designed to discover and retrieve hidden passwords (`VISUALPING{[0-9a-fA-F]{16}}`) across HTML pages, scripts, stylesheets, images, and network requests.

---

## Features

- **HTTP Basic Authentication**: Built-in Playwright authentication context (`http_credentials`) loaded securely from environment variables.
- **Async Concurrency**: Up to 5 concurrent async workers (configurable via `MAX_WORKERS` or `--workers`) operating over an `asyncio.Queue`.
- **Pagination Depth Limiting**: Configurable `PAGINATION_DEPTH = 10` (via constant or `PAGINATION_DEPTH` env variable) to prevent crawling infinite pagination loops (e.g. `?page=99`, `/page/100`).
- **Comprehensive Logging**: Streams timestamped logs to console stdout and persists a timestamped `.log` file in the `logs/` directory. Outputs CSV-friendly formatted logs for dataframe analysis.
- **Full-Spectrum Inspection**:
  - Intercepts network response bodies (both decoded text and raw byte streams).
  - Performs image OCR (`rapidocr-onnxruntime` PaddleOCR ONNX models with `asyncio.to_thread` thread-pool offloading) on intercepted image responses and rendered `<img>` DOM elements.
  - Inspects network request headers and payload data.
  - Inspects client-side storage (`localStorage`, `sessionStorage`, `cookies`, `Cache Storage`, `IndexedDB`, and `Service Workers`).
  - Inspects rendered HTML DOM contents.
- **Resource Discovery**: Discovers both HTML hyperlinks (`<a href>`) and embedded sub-resources (`<script src>`, `<img src>`, `<link href>`, `<iframe src>`, `<form action>`).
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

---

## Running the Crawler

The application is orchestrated by `main.py`. Run the crawler with:

```bash
uv run python main.py
```

### Optional Arguments

```bash
# Custom start URL:
uv run python main.py --url http://54.214.7.161/

# Custom worker count (e.g. 3 workers):
uv run python main.py --workers 3

# Run in headed mode (view browser windows):
uv run python main.py --headed

# Custom log level (DEBUG, INFO, WARNING, ERROR):
uv run python main.py --log-level DEBUG

# Custom log directory:
uv run python main.py --log-dir ./my_logs
```

---

## Analysis & Notebooks

The crawler only output 6 passwords, the other 2 passwords are extracted manually. There is a Jupyter notebook located at `analysis/password.ipynb`.

---

## Running Tests

The project includes both unit tests and an end-to-end (E2E) test against a local mock HTTP server.

```bash
# Run all tests via pytest
uv run pytest tests
```

---

## Architecture & Modular Design

The codebase adheres to the Single Responsibility Principle, split into a clean modular package under `crawler/`:

- **`main.py`**: CLI argument parsing, environment setup, and orchestration.
- **`crawler/core.py`**: The `PasswordCrawler` class, managing concurrent Playwright workers, crawling coordination, and page interaction.
- **`crawler/parsers.py`**: Text analysis, URL normalization, Regex matching for passwords/assets, and content-type classification.
- **`crawler/scripts.py`**: Client-side JavaScript payloads injected into the browser (storage collection, DOM discovery).
- **`crawler/ocr.py`**: Encapsulates `RapidOCR` image processing logic and hidden ASCII extraction.
- **`crawler/utils.py`**: Generic utility functions like logging setup and file writing.
