import argparse
import asyncio
import os

from crawler.core import PasswordCrawler
from crawler.utils import load_env_file, setup_logging

DEFAULT_START_URL = "http://54.214.7.161/"
DEFAULT_MAX_WORKERS = 5
DEFAULT_PAGINATION_DEPTH = 10
TARGET_PASSWORDS_COUNT = 9

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Full-Spectrum Concurrent Password Crawler"
    )
    parser.add_argument(
        "--url",
        default=os.getenv("CRAWLER_START_URL", DEFAULT_START_URL),
        help="Start URL for the crawler",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("MAX_WORKERS", DEFAULT_MAX_WORKERS)),
        help=f"Number of concurrent workers (default: {DEFAULT_MAX_WORKERS})",
    )
    parser.add_argument(
        "--pagination-depth",
        type=int,
        default=int(os.getenv("PAGINATION_DEPTH", DEFAULT_PAGINATION_DEPTH)),
        help=f"Max pagination depth allowed (default: {DEFAULT_PAGINATION_DEPTH})",
    )
    parser.add_argument(
        "--target-count",
        type=int,
        default=int(os.getenv("TARGET_PASSWORDS_COUNT", TARGET_PASSWORDS_COUNT)),
        help=f"Stop early after finding this many passwords (default: {TARGET_PASSWORDS_COUNT})",
    )
    parser.add_argument(
        "--username",
        default=os.getenv("CRAWLER_USERNAME"),
        help="HTTP Basic Auth username (default: CRAWLER_USERNAME env var)",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("CRAWLER_PASSWORD"),
        help="HTTP Basic Auth password (default: CRAWLER_PASSWORD env var)",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run browser in headed mode (default: headless)",
    )
    parser.add_argument(
        "--log-level",
        default=os.getenv("LOG_LEVEL", "INFO"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: INFO)",
    )
    parser.add_argument(
        "--log-dir",
        default=os.getenv("LOG_DIR", "logs"),
        help="Directory to save log files (default: logs)",
    )
    return parser.parse_args()


def main() -> None:
    load_env_file()
    args = parse_args()
    log_file = setup_logging(log_level=args.log_level, log_dir=args.log_dir)

    crawler = PasswordCrawler(
        start_url=args.url,
        username=args.username,
        password=args.password,
        max_workers=args.workers,
        pagination_depth=args.pagination_depth,
        headless=not args.headed,
        log_file_path=log_file,
        target_count=args.target_count,
    )
    asyncio.run(crawler.crawl())


if __name__ == "__main__":
    main()
