# Powerflex Proactive

`PowerflexProactive` runs proactive health checks against multiple PowerFlex servers in parallel.

## Install

```bash
pip install -r requirements.txt
```

## Environment Variables

Required:

- `POWERFLEX_USERNAME`
- `POWERFLEX_PASSWORD`

Optional:

- `POWERFLEX_VERIFY_CERT` (`true`/`false`, default: `false`)
- `POWERFLEX_TIMEOUT` (request timeout in seconds, default: `60`)

## Usage

```python
from powerflex_proactive import PowerflexProactive

powerflexes = [
    {"name": "pfx-prod-1", "url": "10.10.10.11", "bversion": "5.0"},
    {"name": "pfx-prod-2", "url": "https://10.10.10.12:443", "bversion": "4.5"},
]

runner = PowerflexProactive(max_workers=4)
result = runner.run_flow(powerflexes)
print(result)
```

## Output Shape

```python
{
  "<server-name>": {
    "status": "OK" | "ERROR",
    "connection_error": [],
    "volume_over_90_percent": [],
    "storage_pool_failed_capacity": [],
    "storage_pool_degraded_capacity": [],
    "storage_pool_over_90_percent": [],
    "rebuild_backlog_detected": [],
    "inaccessible_capacity_detected": [],
    "protection_domain_not_active": [],
    "declared_version_mismatch": []
  }
}
```

## Notes

- Execution mode is `ProcessPoolExecutor` first, with automatic fallback to `ThreadPoolExecutor` when process-pool runtime/pickling issues are detected.
- Shared credentials are loaded from environment variables and applied to all servers.
- `bversion` is treated as a declared hint and compared to detected API version.
