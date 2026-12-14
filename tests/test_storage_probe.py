import pytest

from ETF_screener import storage_probe


def test_external_storage_preflight_writes_reads_and_cleans_up(tmp_path, monkeypatch, capsys):
    (tmp_path / ".etf-screener-storage").write_text("configured drive")
    parquet = tmp_path / "parquet"
    parquet.mkdir()
    waits = []
    monkeypatch.setattr(storage_probe.time, "sleep", waits.append)

    storage_probe.verify_external_storage({
        "external_storage_root": str(tmp_path), "data": {"parquet": str(parquet)},
    })

    assert waits == [1, 1]
    assert not list(parquet.glob(".etf-screener-probe-*.tmp"))
    assert "3 write/flush/read checks" in capsys.readouterr().out


def test_external_storage_preflight_rejects_missing_marker(tmp_path):
    with pytest.raises(storage_probe.StorageProbeError, match="marker read failed"):
        storage_probe.verify_external_storage({"external_storage_root": str(tmp_path)})


def test_local_storage_skips_external_preflight():
    storage_probe.verify_external_storage({"data": {"parquet": "data/parquet"}})
