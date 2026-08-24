import logging
import os
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("crawler")

def setup_logging(log_level: str = "INFO", log_dir: str = "logs") -> str:
    """Configure logging to stream to both console and a timestamped file in log_dir."""
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    log_file_path = os.path.join(log_dir, f"crawl_{datetime.now():%Y%m%d_%H%M%S}.log")

    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    logger.handlers.clear()  # avoid duplicate output if called twice

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    file_handler = logging.FileHandler(log_file_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return log_file_path


def load_env_file(filepath: str = ".env") -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ."""
    if not os.path.isfile(filepath):
        return
    try:
        for line in Path(filepath).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key, val = key.strip(), val.strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError as e:
        logger.warning(f"Failed to parse .env file: {e}")


def write_asset(directory: str, filename: str, content: bytes | str) -> None:
    """Save a discovered asset to disk, creating the target directory if needed."""
    try:
        path = Path(directory) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    except OSError as e:
        logger.debug(f"Failed to write asset {filename} -> {directory}: {e}")
