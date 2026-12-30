"""Render the published DSLX exports for the standalone and dashboard viewers."""

import csv
import html
import io
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
from urllib.parse import urlencode


COMPRESSION_STRATEGY = "ha_compression_breakout"
AGGREGATE_CSV = "all-markets.csv"


def prospect_exports(data: Path, strategy: str) -> Path:
    return data / "exports" / "scans" / "dslx" / strategy


EXPORTS = prospect_exports(Path(__file__).resolve().parents[2] / "data", COMPRESSION_STRATEGY)
MARKETS = {
    "xetra": "Xetra", "sweden": "Sweden", "norway": "Norway",
    "denmark": "Denmark", "nasdaq": "Nasdaq",
}
MOBILE_COLUMNS = {
    "rank": "Rank", "ticker": "Ticker", "entry_date": "Signal date", "entry_price": "Entry price",
}


def available_strategies(default: Path) -> tuple[str, ...]:
    others = sorted(
        folder.name for folder in default.parent.glob("*")
        if folder != default and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", folder.name)
        and (folder / AGGREGATE_CSV).is_file()
    )
    preferred = (COMPRESSION_STRATEGY,) if default.is_dir() else ()
    return (*preferred, *others)


def strategy_query(strategy: str) -> str:
    return "" if strategy == COMPRESSION_STRATEGY else "?" + urlencode({"strategy": strategy})


def render_html(content: str, *, session: str = "", matching_tickers: int | None = None,
                universe: str = "nasdaq", csv_path: str = "/latest.csv",
                prefix: str = "", compact: bool = False,
                strategy: str = COMPRESSION_STRATEGY, strategies: tuple[str, ...] = ()) -> bytes:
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
    query = strategy_query(strategy)
    nav = []
    for name, label in MARKETS.items():
        current = " aria-current='page'" if name == universe else ""
        nav.append(f"<a href='{prefix}/{name}/{query}'{current}>{label}</a>")
    strategy_options = []
    for name in strategies:
        selected = " selected" if name == strategy else ""
        option = html.escape(name)
        strategy_options.append(f"<option value='{option}'{selected}>{option}</option>")
    strategy_picker = (
        f"<form method='get' action='{prefix}/{universe}/'>"
        f"<label for='strategy'>Strategy</label> <select id='strategy' name='strategy'>"
        f"{''.join(strategy_options)}</select> <button type='submit'>Show</button></form>"
        if len(strategy_options) > 1 else ""
    )
    strategy_label = "Compression breakout" if strategy == COMPRESSION_STRATEGY else html.escape(strategy)
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Latest {market} DSLX prospects</title>"
        "<style>body{font:16px system-ui;margin:1rem;color:#17212b;background:#f6f8fa}"
        "main{max-width:72rem;margin:auto}h1{font-size:clamp(1.4rem,5vw,2rem)}"
        "a{color:#075ca8}p{color:#52606d}nav{display:flex;flex-wrap:wrap;gap:.45rem;margin-bottom:.6rem}"
        "form{margin-bottom:.75rem}select,button{font:inherit;min-height:44px}"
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
        f"{strategy_picker}"
        f"<nav aria-label='Markets'>{''.join(nav)}</nav>"
        f"<p>{strategy_label}{session_label} · {count_label}</p>"
        f"{table}<p><a class='download' href='{csv_path}{query}'>Download latest.csv</a> "
        f"<a class='download' href='{prefix}/{AGGREGATE_CSV}{query}'>Download all markets</a></p>"
        "</main></body></html>"
    ).encode("utf-8")


def render_export(path: Path, content: bytes, *, universe: str, csv_path: str,
                  prefix: str = "", compact: bool = False,
                  strategy: str = COMPRESSION_STRATEGY, strategies: tuple[str, ...] = ()) -> bytes:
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
        strategy=strategy, strategies=strategies,
    )
