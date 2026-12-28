"""Read-only mobile view of the current published DSLX prospects."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from ETF_screener.latest_prospects import EXPORTS, MARKETS, render_export


LATEST = EXPORTS / "nasdaq/latest.csv"


class LatestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in {"/", "/latest.csv"}:
            market, csv_path = "nasdaq", "/latest.csv"
        else:
            market = path.strip("/").split("/", 1)[0]
            csv_path = f"/{market}/latest.csv"
        if market not in MARKETS or path not in {"/", f"/{market}", f"/{market}/", csv_path}:
            self.send_error(404)
            return
        file = LATEST if market == "nasdaq" else EXPORTS / market / "latest.csv"
        try:
            content = file.read_bytes()
        except FileNotFoundError:
            self.send_error(404, "No published latest.csv yet")
            return
        if path != csv_path:
            payload = render_export(file, content, universe=market, csv_path=csv_path)
            media_type = "text/html; charset=utf-8"
        else:
            payload = content
            media_type = "text/csv; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 5002), LatestHandler)
    print("Latest CSV view listening on 127.0.0.1:5002", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
