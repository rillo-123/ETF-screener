"""The mobile CSV view escapes data before rendering it as HTML."""

import importlib.util
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ETF_screener.dashboard import prospects_routes
from ETF_screener.latest_prospects import render_html


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/serve-latest.py"
SPEC = importlib.util.spec_from_file_location("serve_latest", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
view = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(view)


def test_html_table_escapes_csv_cells():
    page = render_html(
        'rank,ticker,signal_date\n1,"<script>alert(1)</script>",2026-12-18\n'
    ).decode("utf-8")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>" not in page
    assert "2026-12-18" in page
    assert "href='/latest.csv'" in page


def test_http_paths_and_missing_csv(tmp_path, monkeypatch):
    from io import BytesIO

    monkeypatch.setattr(view, "LATEST", tmp_path / "latest.csv")
    monkeypatch.setattr(view, "EXPORTS", tmp_path)

    class Request:
        def makefile(self, *args):
            return BytesIO(f"GET {self.path} HTTP/1.0\r\n\r\n".encode())

        def sendall(self, data):
            self.response += data

    def get(path):
        request = Request()
        request.path = path
        request.response = b""
        view.LatestHandler(request, ("127.0.0.1", 0), None)
        return request.response

    assert b"404" in get("/")
    view.LATEST.write_bytes(b"ticker\nAAA\n")
    assert b"404" in get("/private")
    assert get("/latest.csv").endswith(view.LATEST.read_bytes())
    assert b"<td>AAA</td>" in get("/")
    xetra = tmp_path / "xetra"
    xetra.mkdir()
    (xetra / "latest.csv").write_bytes(b"ticker\nSAP.DE\n")
    assert get("/xetra/latest.csv").endswith(b"ticker\nSAP.DE\n")
    assert b"Latest Xetra DSLX prospects" in get("/xetra/")
    assert b"<td>SAP.DE</td>" in get("/xetra/")


def test_dashboard_mobile_view_and_download(tmp_path, monkeypatch):
    monkeypatch.setattr(prospects_routes, "EXPORTS", tmp_path)
    nasdaq = tmp_path / "nasdaq"
    nasdaq.mkdir()
    content = b"rank,ticker,entry_date,entry_price,candles_json\n1,AAA,2026-12-28,42.01234567,[]\n"
    (nasdaq / "latest.csv").write_bytes(content)
    (nasdaq / "latest-summary.json").write_text(
        '{"required_market_date":"2026-12-29","matching_tickers":1}', encoding="utf-8"
    )
    xetra = tmp_path / "xetra"
    xetra.mkdir()
    (xetra / "latest.csv").write_bytes(b"rank,ticker,entry_date,entry_price\n")

    app = FastAPI()
    app.include_router(prospects_routes.router)
    client = TestClient(app)
    response = client.get("/prospects/")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "2026-12-29" in response.text
    assert "42.0123" in response.text
    assert "candles_json" not in response.text
    assert "href='/prospects/xetra/'" in response.text
    assert "No matches for this session." in client.get("/prospects/xetra/").text
    download = client.get("/prospects/nasdaq/latest.csv")
    assert download.content == content
    assert download.headers["content-disposition"] == 'attachment; filename="latest.csv"'
    assert client.get("/prospects/unknown/latest.csv").status_code == 404
    assert client.get("/prospects/sweden/").status_code == 404
