import logging
from typing import Optional

from onnxruntime.capi import onnxruntime_inference_collection  # noqa: F401
from rapidocr_onnxruntime import RapidOCR

logger = logging.getLogger("crawler")

_ocr_engine: Optional[RapidOCR] = None

def get_ocr_engine() -> Optional[RapidOCR]:
    """Lazily construct a single shared RapidOCR instance."""
    global _ocr_engine
    if _ocr_engine is None:
        try:
            _ocr_engine = RapidOCR()
        except Exception as e:
            logger.warning(f"Failed to initialize RapidOCR engine: {e}")
    return _ocr_engine


def ocr_image_bytes(image_bytes: bytes) -> str:
    """Run OCR synchronously; call via asyncio.to_thread() from async code."""
    if not image_bytes:
        return ""
    engine = get_ocr_engine()
    if engine is None:
        return ""
    try:
        result, _ = engine(image_bytes)
    except Exception as e:
        logger.warning(f"OCR failed: {e}")
        return ""
    if not result:
        return ""
    return "\n".join(line[1] for line in result if len(line) > 1 and line[1])


def extract_hidden_ascii(image_bytes: bytes) -> str:
    """Best-effort scan for ASCII text hidden in an image's raw bytes (e.g. steganography)."""
    if not image_bytes:
        return ""
    try:
        return image_bytes.replace(b"\x00", b"").decode("ascii", errors="ignore")
    except Exception as e:
        logger.warning(f"Hidden-text extraction failed: {e}")
        return ""
