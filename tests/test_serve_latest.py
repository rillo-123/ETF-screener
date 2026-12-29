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
