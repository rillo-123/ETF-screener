"""Small read/write check for the configured external price drive."""

from __future__ import annotations

import os
import time
from pathlib import Path
from uuid import uuid4

from ETF_screener.config_loader import get_paths


class StorageProbeError(RuntimeError):
    """The external price drive did not pass its preflight check."""


def verify_external_storage(paths: dict, *, cycles: int = 3) -> None:
    root_value = paths.get("external_storage_root")
    if not root_value:
        return
    root = Path(root_value)
    scratch_dir = Path(paths.get("data", {}).get("parquet", root))
    marker = root / ".etf-screener-storage"
    try:
        with marker.open("rb") as handle:
            handle.read(32)
    except OSError as exc:
        raise StorageProbeError(
            f"Stock Screener storage is unavailable at {root}: marker read failed: {exc}"
        ) from exc

    for index in range(cycles):
        scratch = scratch_dir / f".etf-screener-probe-{os.getpid()}-{uuid4().hex}.tmp"
        payload = os.urandom(4096)
        try:
            with scratch.open("xb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            with scratch.open("rb") as handle:
                if handle.read() != payload:
                    raise StorageProbeError(
                        f"Stock Screener storage is unavailable at {root}: "
                        f"read-back mismatch on check {index + 1}/{cycles}"
                    )
        except OSError as exc:
            raise StorageProbeError(
                f"Stock Screener storage is unavailable at {root}: "
                f"write/read failed on check {index + 1}/{cycles}: {exc}"
            ) from exc
        finally:
            try:
                scratch.unlink(missing_ok=True)
            except OSError as exc:
                raise StorageProbeError(
                    f"Stock Screener storage is unavailable at {root}: "
                    f"temporary file cleanup failed: {exc}"
                ) from exc
        if index + 1 < cycles:
            time.sleep(1)
    print(
        f"External storage preflight passed: {cycles} write/flush/read checks at {scratch_dir}.",
        flush=True,
    )


if __name__ == "__main__":
    try:
        verify_external_storage(get_paths())
    except (RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from exc
