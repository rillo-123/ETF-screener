"""Read-only mobile view of the current published Kronos CSV."""

from __future__ import annotations

import csv
import html
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
LATEST = ROOT / "data/kronos/automated-runs/latest.csv"


def render_html(content: str) -> bytes:
    reader = csv.DictReader(io.StringIO(content))
    fields = reader.fieldnames or []
    rows = list(reader)
    headers = "".join(f"<th>{html.escape(field)}</th>" for field in fields)
    body = "".join(
        "<tr>" + "".join(
            f"<td>{html.escape(row.get(field) or '')}</td>" for field in fields
        ) + "</tr>"
        for row in rows
    )
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Latest Kronos results</title>"
        "<style>body{font:16px system-ui;margin:1.2rem;color:#17212b}"
        "a{color:#075ca8}p{color:#52606d}.table{overflow-x:auto}"
        "table{border-collapse:collapse;white-space:nowrap}"
        "th,td{padding:.55rem .7rem;border-bottom:1px solid #dce3e8;text-align:left}"
        "th{position:sticky;top:0;background:#f2f6f9}</style>"
        "<h1>Latest Kronos results</h1>"
        "<p>Current Nasdaq scan · <a href='/latest.csv'>Download latest.csv</a></p>"
        f"<p>{len(rows)} rows</p><div class='table'><table><thead><tr>{headers}"
        f"</tr></thead><tbody>{body}</tbody></table></div></html>"
    ).encode("utf-8")


class LatestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path not in {"/", "/latest.csv"}:
            self.send_error(404)
            return
        try:
            content = LATEST.read_bytes()
        except FileNotFoundError:
            self.send_error(404, "No published latest.csv yet")
            return
        if path == "/":
            payload = render_html(content.decode("utf-8-sig"))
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
