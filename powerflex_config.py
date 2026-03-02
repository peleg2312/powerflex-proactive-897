"""Shared configuration constants for PowerFlex proactive checks."""

from __future__ import annotations

import os


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    return value in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# Shared credentials for all PowerFlex servers.
POWERFLEX_USERNAME = os.getenv("POWERFLEX_USERNAME", "")
POWERFLEX_PASSWORD = os.getenv("POWERFLEX_PASSWORD", "")

# Connection behavior.
POWERFLEX_VERIFY_CERT = _env_bool("POWERFLEX_VERIFY_CERT", False)
POWERFLEX_TIMEOUT = _env_int("POWERFLEX_TIMEOUT", 60)

# Thresholds.
VOLUME_OVER_PERCENT = _env_float("POWERFLEX_VOLUME_THRESHOLD", 90.0)
STORAGE_POOL_OVER_PERCENT = _env_float("POWERFLEX_STORAGE_POOL_THRESHOLD", 90.0)
