# pvc-resizer

Grow Kubernetes PersistentVolumeClaims **before** they fill up, safely.

Databases and brokers on Kubernetes (Kafka, ClickHouse, MariaDB, PostgreSQL) die the same boring way: a volume
reaches 100%, writes fail, and someone gets paged to run `kubectl edit pvc`. Most CSI drivers can grow a volume
online, so that page can be a controller instead. The catch is doing it without growing disks you didn't mean
to touch, or growing the same disk over and over.

```
 kubelet /stats/summary ──┐                      ┌── usage < threshold ──► leave it alone
 (or Prometheus)          ├─► opted-in PVC ──► policy ── resize running? cooldown? max size? ──► skip + say why
 StorageClass ────────────┘                      └── usage ≥ threshold ──► patch spec.resources.requests.storage
                                                                               + Event + metric + last-resize stamp
```

## Safety rules

| Rule | Why |
|---|---|
| **Opt-in per PVC** (`pvc-resizer.techieowl.io/enabled: "true"`) | It never touches a volume nobody asked it to manage. |
| **No exec, no `df`** | Usage comes from the kubelet, which already measures every mounted volume. No shell needed in your images, no `pods/exec` permission. |
| **One resize at a time** | While `spec` is bigger than `status.capacity`, or a `Resizing` / `FileSystemResizePending` condition is set, it waits. Without this, a resizer sees the old filesystem size on the next loop and grows the disk again, and again. |
| **Cooldown** (default 15m) | Stamped on the PVC, so it survives restarts. |
| **Max size** (default 1Ti) | A runaway writer or a leaked log can't turn into an unlimited cloud bill. At the ceiling it raises a `MaxSizeReached` warning event for a human. |
| **Never shrinks, never deletes** | Kubernetes can't shrink a PVC anyway; this tool only ever patches the requested size upward. |
| **StorageClass check** | Skips classes without `allowVolumeExpansion: true` instead of failing. |
| **Dry run** | `DRY_RUN=true` logs what it would do and changes nothing. |

## Per-PVC settings (annotations)

| Annotation | Default | Example |
|---|---|---|
| `pvc-resizer.techieowl.io/enabled` | — | `"true"` |
| `pvc-resizer.techieowl.io/threshold` | `80` | `"85"` (percent used) |
| `pvc-resizer.techieowl.io/increase` | `20%` | `"50%"` or `"10Gi"` (never less than 1Gi) |
| `pvc-resizer.techieowl.io/max-size` | `1Ti` | `"500Gi"` |
| `pvc-resizer.techieowl.io/cooldown` | `15m` | `"1h"` |
| `pvc-resizer.techieowl.io/last-resize` | written by the controller | |

Cluster-wide defaults come from `DEFAULT_THRESHOLD`, `DEFAULT_INCREASE`, `DEFAULT_MAX_SIZE` and `DEFAULT_COOLDOWN`.

## Install

```bash
kubectl apply -k deploy/
```

It runs as a single replica (two would race on the same PVC). Image: `ghcr.io/avilashs/pvc-resizer`, built by CI
from version tags. To read usage from Prometheus instead of the kubelet, set `STATS_SOURCE=prometheus` and
`PROMETHEUS_URL`; then you can also drop the `nodes/proxy` permission from `deploy/rbac.yaml`.

## Live demo

You need a cluster whose StorageClass allows expansion (AKS `managed-csi`, EKS `gp3`, GKE `standard-rwo`).
kind's default `local-path` class can't expand volumes, so it is not enough for the demo.

```bash
STORAGE_CLASS=managed-csi ./demo/run.sh   # deploys the resizer and a writer that adds 200 MiB every 15 s
./demo/cleanup.sh
```

The demo volume starts at 4Gi with a 12Gi ceiling. Watch it cross 80%, get expanded by 50%, wait out the
cooldown, grow again, and finally stop at the ceiling with a `MaxSizeReached` warning.

## Metrics and dashboard

Prometheus metrics on `:8000/metrics`: `pvc_resizer_usage_percent`, `pvc_resizer_requested_bytes`,
`pvc_resizer_resizes_total{result}`, `pvc_resizer_skips_total{reason}` and `pvc_resizer_errors_total{stage}`.
A Grafana dashboard is in `dashboards/`.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
python -m pvc_resizer          # runs against your current kubectl context
```

The decision logic is a pure function (`pvc_resizer/policy.py`), so every safety rule has a unit test.

## Limits

* Expansion support depends on the CSI driver. Some drivers or older clusters need the pod restarted to grow the
  filesystem; the resizer waits for that rather than resizing again.
* Cloud disks often limit how often a volume can be modified (for example, once every six hours on some
  providers). Set the cooldown to match.
* Growing a disk is a fix for this week, not for capacity planning. Watch `pvc_resizer_resizes_total`: a volume
  that grows every day is telling you something.
