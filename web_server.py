import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None

from quota_fetch import fetch_quota_results

if load_dotenv is not None:
    load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent
HTML_PATH = ROOT_DIR / "quota_viewer.html"
WEB_KEY = os.getenv("WEB_KEY")
CACHE_TTL_SECONDS = 60
CACHE_DATA = None
CACHE_TS = 0.0


class QuotaHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path in ("/", "/quota_viewer.html"):
            if not self.is_authorized(query):
                return
            self.serve_html()
            return
        if path == "/api/quota":
            if not self.is_authorized(query):
                return
            self.serve_quota()
            return
        self.send_error(404, "Not Found")

    def is_authorized(self, query: dict) -> bool:
        if not WEB_KEY:
            self.send_error(500, "WEB_KEY 未配置")
            return False
        key = (query.get("key") or [""])[0]
        if key != WEB_KEY:
            self.send_error(403, "Forbidden")
            return False
        return True

    def serve_html(self) -> None:
        html = HTML_PATH.read_text(encoding="utf-8")
        payload = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def serve_quota(self) -> None:
        cached = self.get_cached_quota()
        if cached is not None:
            self.write_json(200, cached)
            return
        try:
            data = fetch_quota_results()
            self.update_cache(data)
            self.write_json(200, data)
        except Exception as exc:
            self.write_json(500, {"error": str(exc)})

    def get_cached_quota(self):
        if CACHE_DATA is None:
            return None
        if time.time() - CACHE_TS >= CACHE_TTL_SECONDS:
            return None
        return CACHE_DATA

    def update_cache(self, data) -> None:
        global CACHE_DATA, CACHE_TS
        CACHE_DATA = data
        CACHE_TS = time.time()

    def write_json(self, status: int, data) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    port_raw = os.getenv("PORT", "8000")
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise RuntimeError("PORT 必须是数字") from exc
    server = ThreadingHTTPServer(("0.0.0.0", port), QuotaHandler)
    host, bound_port = server.server_address
    print(f"Serving on http://{host}:{bound_port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
