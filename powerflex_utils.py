"""Small helper utilities for PowerFlex proactive checks."""

from __future__ import annotations

from concurrent.futures.process import BrokenProcessPool
from typing import Any
from urllib.parse import urlparse

from PyPowerFlex import PowerFlexClient

from powerflex_config import (
    POWERFLEX_PASSWORD,
    POWERFLEX_TIMEOUT,
    POWERFLEX_USERNAME,
    POWERFLEX_VERIFY_CERT,
)


def connect_powerflex(server_url: str) -> tuple[PowerFlexClient, str]:
    if not POWERFLEX_USERNAME or not POWERFLEX_PASSWORD:
        raise RuntimeError(
            "missing POWERFLEX_USERNAME/POWERFLEX_PASSWORD in powerflex_config.py or environment"
        )
    host, port = parse_host_port(server_url)
    client = PowerFlexClient(
        gateway_address=host,
        gateway_port=port,
        username=POWERFLEX_USERNAME,
        password=POWERFLEX_PASSWORD,
        verify_certificate=POWERFLEX_VERIFY_CERT,
        timeout=POWERFLEX_TIMEOUT,
    )
    client.initialize()
    return client, str(client.system.api_version())


def parse_host_port(raw_url: str) -> tuple[str, int]:
    parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
    if not parsed.hostname:
        raise ValueError(f"invalid url '{raw_url}'")
    return parsed.hostname, int(parsed.port or 443)


def as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, dict):
        for key in ("items", "results", "data", "content"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
        return [value]
    return [value]


def iter_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            yield from iter_dicts(nested)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_dicts(item)


def to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").rstrip("%")
        if not cleaned:
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def first(data: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def label(name: Any, entity_id: Any) -> str:
    if isinstance(name, str) and name.strip():
        return name.strip()
    return str(entity_id) if entity_id is not None else "<unknown>"


def new_result(check_keys: tuple[str, ...]) -> dict:
    result = {"status": "OK"}
    for key in check_keys:
        result[key] = []
    return result


def error_result(check_keys: tuple[str, ...], message: str) -> dict:
    result = new_result(check_keys)
    result["connection_error"].append(f"cant connect: {message}")
    set_status(result, check_keys)
    return result


def set_status(result: dict, check_keys: tuple[str, ...]) -> None:
    result["status"] = "ERROR" if any(result.get(key) for key in check_keys) else "OK"


def is_processpool_runtime_error(exc: Exception) -> bool:
    if isinstance(exc, BrokenProcessPool):
        return True
    if not isinstance(exc, (RuntimeError, TypeError, AttributeError, ImportError)):
        return False
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("pickle", "spawn", "process pool", "brokenprocesspool", "can't get attribute")
    )


def volume_usage_from_object(volume: dict) -> float | None:
    pairs = (
        ("logical_used", "logical_provisioned"),
        ("logicalUsed", "logicalProvisioned"),
        ("capacityInUseInKb", "volumeSizeInKb"),
        ("usedCapacityInKb", "sizeInKb"),
        ("capacityInUseInGb", "volumeSizeInGb"),
        ("usedCapacityInGb", "sizeInGb"),
    )
    for used_key, total_key in pairs:
        used = to_float(volume.get(used_key))
        total = to_float(volume.get(total_key))
        if used is not None and total is not None and total > 0:
            return (used / total) * 100.0
    return None


def load_storage_pool_ctx(client: Any, storage_pool_stat_properties: list[str], cache: dict) -> dict:
    if "storage_pool_ctx" in cache:
        return cache["storage_pool_ctx"]

    pool_names: dict[str, str] = {}
    try:
        pools = as_list(client.storage_pool.get(fields=["id", "name"]))
        pool_names = {
            str(pool.get("id")): label(pool.get("name"), pool.get("id"))
            for pool in pools
            if pool.get("id") is not None
        }
    except Exception:
        pool_names = {}

    try:
        raw = client.utility.get_statistics_for_all_storagepools(
            properties=storage_pool_stat_properties
        )
        stats_by_id: dict[str, dict] = {}
        for item in iter_dicts(raw):
            pool_id = first(item, ("id", "storagePoolId", "resourceId", "entityId"))
            if pool_id is None:
                continue
            selected = {k: item.get(k) for k in storage_pool_stat_properties if k in item}
            if selected:
                stats_by_id.setdefault(str(pool_id), {}).update(selected)

        if not stats_by_id:
            payload = {"rows": [], "error": "storage pool stats format not recognized"}
        else:
            payload = {
                "rows": [
                    {"name": pool_names.get(pool_id, pool_id), "stats": stats}
                    for pool_id, stats in stats_by_id.items()
                ],
                "error": None,
            }
    except Exception as exc:
        payload = {"rows": [], "error": f"storage pool check failed: {exc}"}

    cache["storage_pool_ctx"] = payload
    return payload
