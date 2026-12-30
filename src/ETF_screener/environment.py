"""Read application settings with support for existing deployments."""

import os
from typing import Optional, overload


@overload
def get_setting(name: str, default: str) -> str: ...


@overload
def get_setting(name: str, default: None = None) -> Optional[str]: ...


def get_setting(name: str, default: Optional[str] = None) -> Optional[str]:
    value = os.getenv(f"STOCK_SCREENER_{name}")
    if value is not None:
        return value
    return os.getenv(f"STOCK_SCREENER_{name}", default)
