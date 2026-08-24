import io
import os
import tempfile
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from PIL import Image, ImageDraw
from crawler.parsers import (
    PASSWORD_REGEX,
    PASSWORD_REGEX_BYTES,
    classify_source_type,
    is_within_pagination_depth,
    normalize_url,
    safe_filename,
    find_passwords,
    find_asset_links,
    get_decoded_variants,
)
from crawler.utils import load_env_file
from crawler.ocr import ocr_image_bytes, extract_hidden_ascii


def test_regex_matching():
    # Valid matches
    valid_1 = "VISUALPING{0123456789abcdef}"
    valid_2 = "VISUALPING{ABCDEF0123456789}"
    text = f"prefix {valid_1} middle text {valid_2} suffix"

    matches = PASSWORD_REGEX.findall(text)
    assert matches == [valid_1, valid_2], f"Expected 2 matches, got {matches}"

    # Invalid lengths or characters
    assert not PASSWORD_REGEX.findall("VISUALPING{123}")
    assert not PASSWORD_REGEX.findall("VISUALPING{0123456789abcdefg}")
    assert not PASSWORD_REGEX.findall("VISUALPING{0123456789abcdeZ}")

    # Byte regex matching
    raw_bytes = b"\x89PNG\r\n\x1a\n\x00\x00prefix VISUALPING{deadbeef00112233} suffix"
    byte_matches = PASSWORD_REGEX_BYTES.findall(raw_bytes)
    assert byte_matches == [b"VISUALPING{deadbeef00112233}"]


def test_classify_source_type():
    assert (
        classify_source_type(
            "text/html; charset=utf-8", "document", "http://example.com/index.html"
        )
        == "HTML"
    )
    assert (
        classify_source_type(
            "application/javascript", "script", "http://example.com/app.js"
        )
        == "JavaScript"
    )
    assert (
        classify_source_type("text/css", "stylesheet", "http://example.com/style.css")
        == "CSS"
    )
    assert (
        classify_source_type("image/png", "image", "http://example.com/logo.png")
        == "Image"
    )
    assert (
        classify_source_type("application/json", "fetch", "http://example.com/api/data")
        == "JSON"
    )
    assert (
        classify_source_type("text/plain", "other", "http://example.com/notes.txt")
        == "Text"
    )


def test_normalize_url():
    base = "http://54.214.7.161/pages/index.html"
    assert normalize_url("about.html", base) == "http://54.214.7.161/pages/about.html"
    assert (
        normalize_url("/static/style.css#section", base)
        == "http://54.214.7.161/static/style.css"
    )
    assert normalize_url("javascript:void(0)", base) is None
    assert normalize_url("mailto:test@example.com", base) is None


def test_pagination_depth():
    # Query parameters
    assert (
        is_within_pagination_depth("http://54.214.7.161/report/?page=1", max_depth=5)
        is True
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/report/?page=5", max_depth=5)
        is True
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/report/?page=6", max_depth=5)
        is False
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/report/?page=99", max_depth=5)
        is False
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/items?p=10", max_depth=5)
        is False
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/items?p=3", max_depth=5) is True
    )

    # Path segments
    assert (
        is_within_pagination_depth("http://54.214.7.161/blog/page/3/", max_depth=5)
        is True
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/blog/page/6/", max_depth=5)
        is False
    )

    # Normal non-paginated pages
    assert (
        is_within_pagination_depth("http://54.214.7.161/page.html", max_depth=5) is True
    )
    assert (
        is_within_pagination_depth("http://54.214.7.161/report/", max_depth=5) is True
    )


def test_ocr_helper():
    img = Image.new("RGB", (200, 50), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((10, 10), "TEST", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    text = ocr_image_bytes(buf.getvalue())
    assert isinstance(text, str)


def test_env_loader():
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".env") as f:
        f.write("CRAWLER_USERNAME=test_user\n")
        f.write('CRAWLER_PASSWORD="secret_pass"\n')
        f.write("# Comment line\n")
        f.write("\n")
        temp_path = f.name

    try:
        if "CRAWLER_USERNAME" in os.environ:
            del os.environ["CRAWLER_USERNAME"]
        if "CRAWLER_PASSWORD" in os.environ:
            del os.environ["CRAWLER_PASSWORD"]

        load_env_file(temp_path)
        assert os.environ.get("CRAWLER_USERNAME") == "test_user"
        assert os.environ.get("CRAWLER_PASSWORD") == "secret_pass"
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def test_safe_filename():
    assert safe_filename("http://example.com/app.js") == "app.js"
    assert safe_filename("http://example.com/some/path/") == "index"
    assert safe_filename("http://example.com/path?q=1") == "path"

def test_get_decoded_variants():
    text = "VISUALPING%7B0123456789abcdef%7D"
    variants = get_decoded_variants(text)
    assert text in variants
    assert "VISUALPING{0123456789abcdef}" in variants
    
    b64 = "VklTVUFMUElOR3swMTIzNDU2Nzg5YWJjZGVmfQ=="
    b64_variants = get_decoded_variants(b64)
    assert "VISUALPING{0123456789abcdef}" in b64_variants

def test_find_passwords():
    text = "Find this: VISUALPING{0123456789abcdef} and VklTVUFMUElOR3thYmNkZWYwMTIzNDU2Nzg5fQ=="
    passwords = find_passwords(text)
    assert "VISUALPING{0123456789abcdef}" in passwords
    assert "VISUALPING{abcdef0123456789}" in passwords

def test_find_asset_links():
    text = "background-image: url('http://example.com/bg.png'); /* sourceMappingURL=app.js.map */"
    links = find_asset_links(text)
    assert "http://example.com/bg.png" in links
    assert "app.js.map" in links

def test_extract_hidden_ascii():
    img_data = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRhidden_text_here"
    hidden = extract_hidden_ascii(img_data)
    assert "hidden_text_here" in hidden

if __name__ == "__main__":
    test_regex_matching()
    test_classify_source_type()
    test_normalize_url()
    test_pagination_depth()
    test_ocr_helper()
    test_env_loader()
    test_safe_filename()
    test_get_decoded_variants()
    test_find_passwords()
    test_find_asset_links()
    test_extract_hidden_ascii()
    print("All unit tests passed successfully!")
