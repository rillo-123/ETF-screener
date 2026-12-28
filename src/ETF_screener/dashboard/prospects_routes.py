"""Read-only mobile routes for the current DSLX results."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse

from ETF_screener.latest_prospects import EXPORTS, MARKETS, render_export


router = APIRouter(prefix="/prospects")
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _read_market(market: str) -> tuple[Path, bytes]:
    if market not in MARKETS:
        raise HTTPException(404, "Unknown market")
    path = EXPORTS / market / "latest.csv"
    try:
        return path, path.read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(404, "No published latest.csv yet") from exc


@router.get("/", response_class=HTMLResponse)
@router.get("/{market}/", response_class=HTMLResponse)
def prospect_page(market: str = "nasdaq") -> HTMLResponse:
    path, content = _read_market(market)
    page = render_export(
        path, content, universe=market, csv_path=f"/prospects/{market}/latest.csv",
        prefix="/prospects", compact=True,
    )
    return HTMLResponse(page, headers=HEADERS)


@router.get("/{market}/latest.csv")
def prospect_csv(market: str) -> Response:
    _, content = _read_market(market)
    return Response(
        content, media_type="text/csv",
        headers={**HEADERS, "Content-Disposition": 'attachment; filename="latest.csv"'},
    )
