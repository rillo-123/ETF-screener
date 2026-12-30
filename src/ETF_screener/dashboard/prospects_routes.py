"""Read-only mobile routes for the current DSLX results."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse

from ETF_screener.latest_prospects import (
    AGGREGATE_CSV, COMPRESSION_STRATEGY, EXPORTS, MARKETS, available_strategies, render_export,
)


router = APIRouter(prefix="/prospects")
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _strategy_path(strategy: str | None) -> tuple[str, Path, tuple[str, ...]]:
    choices = available_strategies(EXPORTS)
    if strategy is None:
        if not choices:
            raise HTTPException(404, "No published DSLX strategies yet")
        strategy = choices[0]
    if strategy not in choices:
        raise HTTPException(404, "Unknown strategy")
    root = EXPORTS if strategy == COMPRESSION_STRATEGY else EXPORTS.parent / strategy
    return strategy, root, choices


def _read_market(market: str, root: Path) -> tuple[Path, bytes]:
    if market not in MARKETS:
        raise HTTPException(404, "Unknown market")
    path = root / market / "latest.csv"
    try:
        return path, path.read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(404, "No published latest.csv yet") from exc


@router.get("/", response_class=HTMLResponse)
@router.get("/{market}/", response_class=HTMLResponse)
def prospect_page(market: str = "nasdaq", strategy: str | None = None) -> HTMLResponse:
    strategy, root, choices = _strategy_path(strategy)
    path, content = _read_market(market, root)
    page = render_export(
        path, content, universe=market, csv_path=f"/prospects/{market}/latest.csv",
        prefix="/prospects", compact=True,
        strategy=strategy, strategies=choices,
    )
    return HTMLResponse(page, headers=HEADERS)


@router.get("/{market}/latest.csv")
def prospect_csv(market: str, strategy: str | None = None) -> Response:
    _, root, _ = _strategy_path(strategy)
    _, content = _read_market(market, root)
    return _download(content, "latest.csv")


@router.get(f"/{AGGREGATE_CSV}")
def aggregate_csv(strategy: str | None = None) -> Response:
    _, root, _ = _strategy_path(strategy)
    try:
        content = (root / AGGREGATE_CSV).read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(404, "No published aggregate yet") from exc
    return _download(content, AGGREGATE_CSV)


def _download(content: bytes, filename: str) -> Response:
    return Response(
        content, media_type="text/csv",
        headers={**HEADERS, "Content-Disposition": f'attachment; filename="{filename}"'},
    )
