"""The mobile CSV view escapes data before rendering it as HTML."""

import importlib.util
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/serve-latest.py"
SPEC = importlib.util.spec_from_file_location("serve_latest", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
view = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(view)


def test_html_table_escapes_csv_cells():
    page = view.render_html(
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
