"""Read-only mobile view of the current published DSLX prospects."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from ETF_screener.latest_prospects import (
    AGGREGATE_CSV, COMPRESSION_STRATEGY, EXPORTS, MARKETS, available_strategies, render_export,
)


LATEST = EXPORTS / "nasdaq/latest.csv"


class LatestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        strategies = available_strategies(EXPORTS)
        if not strategies:
            self.send_error(404, "No published DSLX strategies yet")
            return
        strategy = parse_qs(url.query).get("strategy", [strategies[0]])[0]
        if strategy not in strategies:
            self.send_error(404, "Unknown strategy")
            return
        root = EXPORTS if strategy == COMPRESSION_STRATEGY else EXPORTS.parent / strategy
        if path == f"/{AGGREGATE_CSV}":
            file, csv_path = root / AGGREGATE_CSV, path
            market = None
        elif path in {"/", "/latest.csv"}:
            market, csv_path = "nasdaq", "/latest.csv"
            file = LATEST if strategy == COMPRESSION_STRATEGY else root / market / "latest.csv"
        else:
            market = path.strip("/").split("/", 1)[0]
            csv_path = f"/{market}/latest.csv"
            if market not in MARKETS or path not in {f"/{market}", f"/{market}/", csv_path}:
                self.send_error(404)
                return
            file = root / market / "latest.csv"
        try:
            content = file.read_bytes()
        except FileNotFoundError:
            self.send_error(404, "No published latest.csv yet")
            return
        if market is not None and path != csv_path:
            payload = render_export(
                file, content, universe=market, csv_path=csv_path,
                strategy=strategy, strategies=strategies,
            )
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
