"""End-to-end test against a local mock HTTP server."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from crawler import PasswordCrawler
TARGET_PASSWORDS_COUNT = 8

# Mock basic auth credentials
MOCK_USER = "crawler_test_user"
MOCK_PASS = "crawler_test_pass"
BASIC_AUTH_HEADER = (
    "Basic " + base64.b64encode(f"{MOCK_USER}:{MOCK_PASS}".encode()).decode()
)

MOCK_PASSWORDS = [
    "VISUALPING{1111111111111111}",  # in HTML text
    "VISUALPING{2222222222222222}",  # in JS file
    "VISUALPING{3333333333333333}",  # in CSS file
    "VISUALPING{4444444444444444}",  # in custom header
    "VISUALPING{5555555555555555}",  # in raw image bytes
    "VISUALPING{6666666666666666}",  # in JSON response
    "VISUALPING{7777777777777777}",  # in localStorage / sessionStorage
    "VISUALPING{8888888888888888}",  # in cookie
]


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Quiet logs

    def do_GET(self):
        auth = self.headers.get("Authorization")
        if auth != BASIC_AUTH_HEADER:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Test"')
            self.end_headers()
            self.wfile.write(b"Unauthorized")
            return

        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("X-Custom-Password", MOCK_PASSWORDS[3])
            self.send_header("Set-Cookie", f"session_auth={MOCK_PASSWORDS[7]}; Path=/")
            self.end_headers()
            html = f"""<!DOCTYPE html>
            <html>
            <head>
                <link rel="stylesheet" href="/style.css">
                <script src="/app.js"></script>
                <script>
                    localStorage.setItem('user_token', '{MOCK_PASSWORDS[6]}');
                    sessionStorage.setItem('session_token', '{MOCK_PASSWORDS[6]}');
                </script>
            </head>
            <body>
                <h1>Mock Challenge</h1>
                <p>Visible password: {MOCK_PASSWORDS[0]}</p>
                <img src="/image.png" alt="Test image">
            </body>
            </html>"""
            self.wfile.write(html.encode())

        elif self.path == "/style.css":
            self.send_response(200)
            self.send_header("Content-Type", "text/css")
            self.end_headers()
            css = f"/* CSS Comment: {MOCK_PASSWORDS[2]} */ body {{ background: #000; }}"
            self.wfile.write(css.encode())

        elif self.path == "/app.js":
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.end_headers()
            js = f"""
            // Secret JS: {MOCK_PASSWORDS[1]}
            fetch('/api/data.json');
            """
            self.wfile.write(js.encode())

        elif self.path == "/api/data.json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            json_data = f'{{"token": "{MOCK_PASSWORDS[5]}"}}'
            self.wfile.write(json_data.encode())

        elif self.path == "/image.png":
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            # 1x1 transparent png with embedded password in bytes
            img_data = (
                b"\x89PNG\r\n\x1a\n"
                + MOCK_PASSWORDS[4].encode()
                + b"\x00\x00\x00\rIHDR"
            )
            self.wfile.write(img_data)

        elif self.path == "/subpage.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            html = f"<html><body><p>Subpage: {MOCK_PASSWORDS[6]}</p></body></html>"
            self.wfile.write(html.encode())

        elif self.path == "/form_target.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            html = f"<html><body><p>Form target: {MOCK_PASSWORDS[7]}</p></body></html>"
            self.wfile.write(html.encode())

        else:
            self.send_response(404)
            self.end_headers()


def run_e2e():
    server = HTTPServer(("127.0.0.1", 8989), MockHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        crawler = PasswordCrawler(
            start_url="http://127.0.0.1:8989/",
            username=MOCK_USER,
            password=MOCK_PASS,
            max_workers=3,
            headless=True,
        )
        asyncio.run(crawler.crawl())

        assert len(crawler.passwords) == TARGET_PASSWORDS_COUNT, (
            f"Expected 8 passwords, got {len(crawler.passwords)}"
        )
        for pwd in MOCK_PASSWORDS:
            assert pwd in crawler.passwords, f"Missing password {pwd}"

        print(
            "\n[SUCCESS] All 8 passwords correctly retrieved and classified in E2E test!"
        )
    finally:
        server.shutdown()


if __name__ == "__main__":
    run_e2e()
