"""Read-only mobile view of the current published DSLX prospects."""

from __future__ import annotations

import csv
import html
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
EXPORTS = ROOT / "data/exports/scans/dslx"
LATEST = EXPORTS / "nasdaq/latest.csv"
MARKETS = {"xetra": "Xetra", "sweden": "Sweden", "nasdaq": "Nasdaq"}


def render_html(content: str, *, session: str = "", matching_tickers: int | None = None,
                universe: str = "nasdaq", csv_path: str = "/latest.csv") -> bytes:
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
    session_label = f" · {html.escape(session)}" if session else ""
    count_label = f"{len(rows)} of {matching_tickers} matches shown" if matching_tickers is not None else f"{len(rows)} rows"
    market = MARKETS[universe]
    navigation = " · ".join(f"<a href='/{name}/'>{label}</a>" for name, label in MARKETS.items())
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Latest {market} DSLX prospects</title>"
        "<style>body{font:16px system-ui;margin:1.2rem;color:#17212b}"
        "a{color:#075ca8}p{color:#52606d}.table{overflow-x:auto}"
        "table{border-collapse:collapse;white-space:nowrap}"
        "th,td{padding:.55rem .7rem;border-bottom:1px solid #dce3e8;text-align:left}"
        "th{position:sticky;top:0;background:#f2f6f9}</style>"
        f"<h1>Latest {market} DSLX prospects</h1>"
        f"<nav>{navigation}</nav>"
        f"<p>Compression breakout{session_label} · <a href='{csv_path}'>Download latest.csv</a></p>"
        f"<p>{count_label}</p><div class='table'><table><thead><tr>{headers}"
        f"</tr></thead><tbody>{body}</tbody></table></div></html>"
    ).encode("utf-8")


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
            try:
                summary = json.loads(file.with_name("latest-summary.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                summary = {}
            if not isinstance(summary, dict):
                summary = {}
            matching_tickers = summary.get("matching_tickers")
            payload = render_html(
                content.decode("utf-8-sig"), session=str(summary.get("required_market_date") or ""),
                matching_tickers=matching_tickers if type(matching_tickers) is int else None,
                universe=market, csv_path=csv_path,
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
