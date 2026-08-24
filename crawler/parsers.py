import base64
import hashlib
import re
import urllib.parse
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse, urlunparse

PASSWORD_REGEX = re.compile(r"VISUALPING\{[0-9a-fA-F]{16}\}")
PASSWORD_REGEX_BYTES = re.compile(rb"VISUALPING\{[0-9a-fA-F]{16}\}")

PAGINATION_KEY_REGEX = re.compile(
    r"^(page|p|pg|paged|page_id|page_no|page_num)$", re.IGNORECASE
)
PAGINATION_PATH_REGEX = re.compile(r"/(?:page|pages|p)/(\d+)(?:/|$)", re.IGNORECASE)
CSS_URL_REGEX = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", re.IGNORECASE)
SOURCEMAP_REGEX = re.compile(r"(?:sourceMappingURL|sourceURL)=\s*(\S+)", re.IGNORECASE)
BASE64_PATTERN = re.compile(r"[A-Za-z0-9+/=]{20,}")

EXTENSION_TYPES = {
    "Image": (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp"),
    "Font": (".woff", ".woff2", ".ttf", ".otf", ".eot"),
    "JavaScript": (".js", ".mjs", ".ts", ".map"),
    "CSS": (".css",),
    "JSON": (".json",),
    "XML": (".xml",),
    "Text": (".txt", ".log"),
    "HTML": (".html", ".htm"),
    "WebAssembly": (".wasm",),
}

_SOURCE_SIGNATURES = (
    ("Image", ("image",), ("image",), EXTENSION_TYPES["Image"]),
    ("Font", ("font",), ("font",), EXTENSION_TYPES["Font"]),
    (
        "JavaScript",
        ("javascript", "ecmascript"),
        ("script",),
        EXTENSION_TYPES["JavaScript"],
    ),
    ("CSS", ("text/css",), ("stylesheet",), EXTENSION_TYPES["CSS"]),
    ("JSON", ("json",), (), EXTENSION_TYPES["JSON"]),
    ("XML", ("xml",), (), EXTENSION_TYPES["XML"]),
    ("Text", ("text/plain",), (), EXTENSION_TYPES["Text"]),
    ("HTML", ("text/html",), ("document",), EXTENSION_TYPES["HTML"]),
    ("WebAssembly", ("wasm",), (), EXTENSION_TYPES["WebAssembly"]),
)


def classify_source_type(content_type: str, resource_type: str, url: str) -> str:
    """Classify a response by content-type, Playwright resource type, or file extension."""
    ct = content_type.lower()
    rt = resource_type.lower()
    path = urlparse(url).path.lower()

    for source, ct_markers, rt_markers, extensions in _SOURCE_SIGNATURES:
        if (
            any(marker in ct for marker in ct_markers)
            or rt in rt_markers
            or path.endswith(extensions)
        ):
            return source
    if rt in ("xhr", "fetch"):
        return "Network Response"
    return "Other"


def url_hostname(url: str) -> str:
    """Lowercased hostname of a URL, or '' if it can't be parsed."""
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def normalize_url(url: str, base_url: str) -> Optional[str]:
    """Resolve a possibly-relative URL against base_url and strip its fragment."""
    try:
        resolved, _ = urldefrag(urljoin(base_url, url.strip()))
        parsed = urlparse(resolved)
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not hostname:
        return None

    netloc = hostname.lower()
    if port is not None and port not in (80, 443):
        netloc = f"{netloc}:{port}"

    return urlunparse((scheme, netloc, parsed.path, parsed.params, parsed.query, ""))


def is_within_pagination_depth(url: str, max_depth: int) -> bool:
    """Reject URLs whose page/pagination number exceeds max_depth."""
    parsed = urlparse(url)

    for key, values in parse_qs(parsed.query).items():
        if PAGINATION_KEY_REGEX.match(key) and any(
            v.isdigit() and int(v) > max_depth for v in values
        ):
            return False

    path_match = PAGINATION_PATH_REGEX.search(parsed.path)
    return not (path_match and int(path_match.group(1)) > max_depth)


def get_decoded_variants(text: str) -> list[str]:
    """Return [text, url-decoded text, *base64-decoded substrings], deduplicated."""
    variants = [text]

    try:
        unquoted = urllib.parse.unquote(text)
        if unquoted != text:
            variants.append(unquoted)
    except Exception:
        pass

    for match in BASE64_PATTERN.finditer(text):
        try:
            decoded = base64.b64decode(match.group(0)).decode("utf-8", errors="ignore")
            if decoded:
                variants.append(decoded)
        except Exception:
            continue

    return list(dict.fromkeys(variants))


def find_passwords(text: str) -> list[str]:
    """Search text and its decoded variants for password matches (deduplicated)."""
    return list(
        dict.fromkeys(
            match.group(0)
            for variant in get_decoded_variants(text)
            for match in PASSWORD_REGEX.finditer(variant)
        )
    )


def find_asset_links(text: str) -> list[str]:
    """Extract CSS url(...) targets and JS sourcemap references from a text body."""
    css_urls = [m.group(1).strip() for m in CSS_URL_REGEX.finditer(text)]
    sourcemap_urls = [m.group(1).strip() for m in SOURCEMAP_REGEX.finditer(text)]
    return [url for url in css_urls + sourcemap_urls if not url.startswith("data:")]


def safe_filename(url: str, default: str = "index") -> str:
    """Filesystem-safe filename derived from a URL."""
    name = re.sub(
        r"[^A-Za-z0-9._-]", "_", urlparse(url).path.rsplit("/", 1)[-1] or default
    )
    suffix = Path(name).suffix
    stem = name[: -len(suffix)] if suffix else name
    if stem in ("", ".", ".."):
        stem = default
    return f"{stem}{suffix}"
