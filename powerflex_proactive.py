"""Simple proactive checks for Dell PowerFlex."""

from __future__ import annotations

import os
import re
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from typing import Any

from powerflex_config import STORAGE_POOL_OVER_PERCENT, VOLUME_OVER_PERCENT
from powerflex_utils import (
    as_list,
    connect_powerflex,
    error_result,
    first,
    is_processpool_runtime_error,
    iter_dicts,
    label,
    load_storage_pool_ctx,
    new_result,
    set_status,
    to_float,
    volume_usage_from_object,
)

STORAGE_POOL_STAT_PROPERTIES = [
    "failedCapacityInKb",
    "degradedFailedCapacityInKb",
    "degradedHealthyCapacityInKb",
    "overallUsageRatio",
    "capacityInUseInKb",
    "maxCapacityInKb",
    "pendingFwdRebuildCapacityInKb",
    "pendingBckRebuildCapacityInKb",
    "pendingNormRebuildCapacityInKb",
    "pendingRebalanceCapacityInKb",
    "inaccessibleCapacityInKb",
    "unreachableUnusedCapacityInKb",
]

REBUILD_PENDING_KEYS = (
    "pendingFwdRebuildCapacityInKb",
    "pendingBckRebuildCapacityInKb",
    "pendingNormRebuildCapacityInKb",
    "pendingRebalanceCapacityInKb",
)


class PowerflexProactive:
    """Run proactive checks against multiple PowerFlex servers."""

    def __init__(self, max_workers: int = 6):
        self.max_workers = max_workers
    
    def run_flow(self, powerflexes: list[dict]) -> dict[str, dict]:
        """Main function: run all checks for all servers."""
        servers = [
            {"name": item["name"], "url": item["url"]}
            for item in powerflexes
        ]

        if not servers:
            return {}


        try:
            with ProcessPoolExecutor(max_workers=self.max_workers) as pool:
                futures = [pool.submit(_evaluate_server, server) for server in servers]
                results: dict[str, dict] = {}
                for future in as_completed(futures):
                    name, payload = future.result()
                    results[name] = payload
        except Exception as exc:
            if not is_processpool_runtime_error(exc):
                raise
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futures = [pool.submit(_evaluate_server, server) for server in servers]
                results = {}
                for future in as_completed(futures):
                    name, payload = future.result()
                    results[name] = payload

        return {
            server["name"]: results.get(server["name"], error_result(RESULT_KEYS, "execution result missing"))
            for server in servers
        }


def _evaluate_server(server: dict) -> tuple[str, dict]:
    name = server["name"]
    result = new_result(RESULT_KEYS)

    try:
        client, detected_version = connect_powerflex(server["url"])
    except Exception as exc:
        result["connection_error"].append(f"cant connect: {exc}")
        set_status(result, RESULT_KEYS)
        return name, result

    ctx = {
        "server": server,
        "client": client,
        "detected_version": detected_version,
        "cache": {},
    }

    for check_name, check_func in CHECK_MAP.items():
        try:
            result[check_name].extend(check_func(ctx))
        except Exception as exc:
            result[check_name].append(f"{check_name} check failed: {exc}")

    set_status(result, RESULT_KEYS)
    return name, result


def _check_volume_over_90_percent(ctx: dict) -> list[str]:
    client = ctx["client"]
    detected_version = str(ctx.get("detected_version", ""))
    messages: list[str] = []

    try:
        volumes = as_list(client.volume.get())
    except Exception as exc:
        return [f"volume check failed: {exc}"]

    if not volumes:
        return []

    ids = [str(v.get("id")) for v in volumes if v.get("id") is not None]
    metrics: dict[str, tuple[float, float]] = {}
    major_match = re.search(r"\d+", detected_version)
    major = int(major_match.group()) if major_match else 0

    # PowerFlex 5.x+ path.
    if major >= 5:
        try:
            raw = client.utility.query_metrics_for_all_volumes_gen2(
                ids=ids, metrics=["logical_used", "logical_provisioned"]
            )
            for item in iter_dicts(raw):
                vol_id = first(item, ("id", "volumeId", "resourceId", "entityId"))
                if vol_id is None:
                    continue

                nested = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
                used = to_float(item.get("logical_used"))
                total = to_float(item.get("logical_provisioned"))
                if used is None:
                    used = to_float(nested.get("logical_used"))
                if total is None:
                    total = to_float(nested.get("logical_provisioned"))
                if used is not None and total is not None:
                    metrics[str(vol_id)] = (used, total)
        except Exception:
            metrics = {}

    # PowerFlex 4.x path (including 4.5 and 4.6).
    else:
        try:
            raw = client.volume.query_selected_statistics(
                properties=["capacityInUseInKb", "volumeSizeInKb"],
                ids=ids,
            )
            for item in iter_dicts(raw):
                vol_id = first(item, ("id", "volumeId", "resourceId", "entityId"))
                if vol_id is None:
                    continue
                used = to_float(item.get("capacityInUseInKb"))
                total = to_float(item.get("volumeSizeInKb"))
                if used is not None and total is not None:
                    metrics[str(vol_id)] = (used, total)
        except Exception:
            # Last fallback for 4.x: per-volume statistics.
            for vol_id in ids:
                try:
                    stat = client.volume.get_statistics(vol_id)
                    used = None
                    total = None
                    for item in iter_dicts(stat):
                        used = used if used is not None else to_float(item.get("capacityInUseInKb"))
                        total = total if total is not None else to_float(item.get("volumeSizeInKb"))
                    if used is not None and total is not None:
                        metrics[vol_id] = (used, total)
                except Exception:
                    continue

    computed = 0
    for volume in volumes:
        vol_id = str(volume.get("id", ""))
        usage = None
        if vol_id in metrics:
            used, total = metrics[vol_id]
            if total > 0:
                usage = (used / total) * 100.0
        if usage is None:
            usage = volume_usage_from_object(volume)
        if usage is None:
            continue

        computed += 1
        if usage >= VOLUME_OVER_PERCENT:
            messages.append(
                f"volume '{label(volume.get('name'), volume.get('id'))}' is {usage:.1f}% used"
            )

    if computed == 0:
        messages.append("volume usage could not be calculated from available data")
    return messages


def _check_storage_pool_failed_capacity(ctx: dict) -> list[str]:
    pool_ctx = load_storage_pool_ctx(ctx["client"], STORAGE_POOL_STAT_PROPERTIES, ctx["cache"])
    if pool_ctx["error"]:
        return [pool_ctx["error"]]

    messages: list[str] = []
    for row in pool_ctx["rows"]:
        value = to_float(row["stats"].get("failedCapacityInKb")) or 0.0
        if value > 0:
            messages.append(f"storage pool '{row['name']}' has failed capacity {value:.0f} KB")
    return messages


def _check_storage_pool_degraded_capacity(ctx: dict) -> list[str]:
    pool_ctx = load_storage_pool_ctx(ctx["client"], STORAGE_POOL_STAT_PROPERTIES, ctx["cache"])
    if pool_ctx["error"]:
        return [pool_ctx["error"]]

    messages: list[str] = []
    for row in pool_ctx["rows"]:
        degraded_failed = to_float(row["stats"].get("degradedFailedCapacityInKb")) or 0.0
        degraded_healthy = to_float(row["stats"].get("degradedHealthyCapacityInKb")) or 0.0
        if degraded_failed > 0 or degraded_healthy > 0:
            messages.append(
                f"storage pool '{row['name']}' has degraded capacity "
                f"(failed={degraded_failed:.0f} KB, healthy={degraded_healthy:.0f} KB)"
            )
    return messages


def _check_storage_pool_over_90_percent(ctx: dict) -> list[str]:
    pool_ctx = load_storage_pool_ctx(ctx["client"], STORAGE_POOL_STAT_PROPERTIES, ctx["cache"])
    if pool_ctx["error"]:
        return [pool_ctx["error"]]

    messages: list[str] = []
    for row in pool_ctx["rows"]:
        stats = row["stats"]
        ratio = to_float(stats.get("overallUsageRatio"))
        if ratio is None:
            used = to_float(stats.get("capacityInUseInKb"))
            total = to_float(stats.get("maxCapacityInKb"))
            usage = (used / total * 100.0) if used is not None and total and total > 0 else None
        else:
            usage = ratio * 100.0 if ratio <= 1 else ratio

        if usage is not None and usage >= STORAGE_POOL_OVER_PERCENT:
            messages.append(f"storage pool '{row['name']}' is {usage:.1f}% used")
    return messages


def _check_rebuild_backlog_detected(ctx: dict) -> list[str]:
    pool_ctx = load_storage_pool_ctx(ctx["client"], STORAGE_POOL_STAT_PROPERTIES, ctx["cache"])
    if pool_ctx["error"]:
        return [pool_ctx["error"]]

    messages: list[str] = []
    for row in pool_ctx["rows"]:
        backlog = sum((to_float(row["stats"].get(k)) or 0.0) for k in REBUILD_PENDING_KEYS)
        if backlog > 0:
            messages.append(f"storage pool '{row['name']}' has rebuild backlog {backlog:.0f} KB")
    return messages


def _check_inaccessible_capacity_detected(ctx: dict) -> list[str]:
    pool_ctx = load_storage_pool_ctx(ctx["client"], STORAGE_POOL_STAT_PROPERTIES, ctx["cache"])
    if pool_ctx["error"]:
        return [pool_ctx["error"]]

    messages: list[str] = []
    for row in pool_ctx["rows"]:
        inaccessible = (to_float(row["stats"].get("inaccessibleCapacityInKb")) or 0.0) + (
            to_float(row["stats"].get("unreachableUnusedCapacityInKb")) or 0.0
        )
        if inaccessible > 0:
            messages.append(
                f"storage pool '{row['name']}' has inaccessible/unreachable capacity {inaccessible:.0f} KB"
            )
    return messages


def _check_protection_domain_not_active(ctx: dict) -> list[str]:
    client = ctx["client"]
    try:
        domains = as_list(client.protection_domain.get(fields=["id", "name", "protectionDomainState"]))
    except Exception:
        try:
            domains = as_list(client.protection_domain.get())
        except Exception as exc:
            return [f"protection domain check failed: {exc}"]

    messages: list[str] = []
    for domain in domains:
        state = str(domain.get("protectionDomainState") or domain.get("state") or "").strip()
        if state and state.lower() != "active":
            messages.append(
                f"protection domain '{label(domain.get('name'), domain.get('id'))}' state is '{state}'"
            )
    return messages


CHECK_MAP = {
    "volume_over_90_percent": _check_volume_over_90_percent,
    "storage_pool_failed_capacity": _check_storage_pool_failed_capacity,
    "storage_pool_degraded_capacity": _check_storage_pool_degraded_capacity,
    "storage_pool_over_90_percent": _check_storage_pool_over_90_percent,
    "rebuild_backlog_detected": _check_rebuild_backlog_detected,
    "inaccessible_capacity_detected": _check_inaccessible_capacity_detected,
    "protection_domain_not_active": _check_protection_domain_not_active,
}
RESULT_KEYS = ("connection_error", *CHECK_MAP.keys())
