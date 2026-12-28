"""Render the published DSLX exports for the standalone and dashboard viewers."""

import csv
import html
import io
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path


EXPORTS = Path(__file__).resolve().parents[2] / "data/exports/scans/dslx"
MARKETS = {"xetra": "Xetra", "sweden": "Sweden", "nasdaq": "Nasdaq"}
MOBILE_COLUMNS = {
    "rank": "Rank", "ticker": "Ticker", "entry_date": "Signal date", "entry_price": "Entry price",
}


def render_html(content: str, *, session: str = "", matching_tickers: int | None = None,
                universe: str = "nasdaq", csv_path: str = "/latest.csv",
                prefix: str = "", compact: bool = False) -> bytes:
    reader = csv.DictReader(io.StringIO(content))
    fields = reader.fieldnames or []
    labels = dict.fromkeys(fields)
    if compact:
        labels = {field: label for field, label in MOBILE_COLUMNS.items() if field in labels}
    rows = list(reader)
    if compact:
        for row in rows:
            try:
                row["entry_price"] = format(Decimal(row.get("entry_price") or ""), ".6g")
            except InvalidOperation:
                continue
    headers = "".join(f"<th scope='col'>{html.escape(label or field)}</th>"
                      for field, label in labels.items())
    body = "".join(
        "<tr>" + "".join(
            f"<td>{html.escape(row.get(field) or '')}</td>" for field in labels
        ) + "</tr>"
        for row in rows
    )
    table = (
        f"<div class='table'><table><thead><tr>{headers}</tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
        if rows else "<p class='empty'>No matches for this session.</p>"
    )
    session_label = f" · {html.escape(session)}" if session else ""
    count_label = (
        f"{len(rows)} of {matching_tickers} matches shown" if matching_tickers is not None
        else f"{len(rows)} rows"
    )
    market = MARKETS[universe]
    nav = []
    for name, label in MARKETS.items():
        current = " aria-current='page'" if name == universe else ""
        nav.append(f"<a href='{prefix}/{name}/'{current}>{label}</a>")
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Latest {market} DSLX prospects</title>"
        "<style>body{font:16px system-ui;margin:1rem;color:#17212b;background:#f6f8fa}"
        "main{max-width:72rem;margin:auto}h1{font-size:clamp(1.4rem,5vw,2rem)}"
        "a{color:#075ca8}p{color:#52606d}nav{display:flex;flex-wrap:wrap;gap:.45rem}"
        "nav a,.download{box-sizing:border-box;display:inline-flex;align-items:center;"
        "min-height:44px;padding:.4rem .8rem;border:1px solid #d5dfe6;"
        "border-radius:.5rem;background:white;text-decoration:none}"
        "nav a[aria-current]{background:#075ca8;border-color:#075ca8;color:white}"
        ".table{overflow-x:auto;border-radius:.5rem;background:white}"
        "table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:.875rem}"
        "th,td{padding:.55rem .5rem;border-bottom:1px solid #dce3e8;text-align:left}"
        "th{background:#e8eff5}.empty{padding:1rem;border-radius:.5rem;background:white}"
        "</style></head><body><main>"
        f"<h1>Latest {market} DSLX prospects</h1>"
        f"<nav aria-label='Markets'>{''.join(nav)}</nav>"
        f"<p>Compression breakout{session_label} · {count_label}</p>"
        f"{table}<p><a class='download' href='{csv_path}'>Download latest.csv</a></p>"
        "</main></body></html>"
    ).encode("utf-8")


def render_export(path: Path, content: bytes, *, universe: str, csv_path: str,
                  prefix: str = "", compact: bool = False) -> bytes:
    try:
        summary = json.loads(path.with_name("latest-summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        summary = {}
    if not isinstance(summary, dict):
        summary = {}
    matching_tickers = summary.get("matching_tickers")
    return render_html(
        content.decode("utf-8-sig"), session=str(summary.get("required_market_date") or ""),
        matching_tickers=matching_tickers if type(matching_tickers) is int else None,
        universe=universe, csv_path=csv_path, prefix=prefix, compact=compact,
    )
