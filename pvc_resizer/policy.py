"""The resize decision, as a pure function, so every safety rule can be unit tested without a cluster."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from .quantity import GI, to_bytes, to_gi

PREFIX = "pvc-resizer.techieowl.io/"
ENABLED = PREFIX + "enabled"          # "true" opts a PVC in; nothing else is ever touched
THRESHOLD = PREFIX + "threshold"      # percent used that triggers a resize, default 80
INCREASE = PREFIX + "increase"        # "20%" of the current size, or an absolute step like "10Gi"
MAX_SIZE = PREFIX + "max-size"        # hard ceiling, e.g. "500Gi"
COOLDOWN = PREFIX + "cooldown"        # minimum time between resizes, e.g. "15m"
LAST_RESIZE = PREFIX + "last-resize"  # written by the controller (UTC ISO-8601)

MIN_STEP = GI  # never grow by less than 1Gi


@dataclass(frozen=True)
class Defaults:
    threshold: float = 80.0
    increase: str = "20%"
    max_size: str = "1Ti"
    cooldown: str = "15m"


@dataclass(frozen=True)
class PVC:
    namespace: str
    name: str
    requested_bytes: int          # spec.resources.requests.storage
    capacity_bytes: Optional[int]  # status.capacity.storage (what the volume really is)
    resizing: bool                # a Resizing / FileSystemResizePending condition is present
    expandable: bool              # the StorageClass has allowVolumeExpansion: true
    annotations: dict


@dataclass(frozen=True)
class Usage:
    used_bytes: int
    capacity_bytes: int  # filesystem size as the kubelet sees it

    @property
    def percent(self) -> float:
        return 100.0 * self.used_bytes / self.capacity_bytes if self.capacity_bytes else 0.0


@dataclass(frozen=True)
class Decision:
    resize: bool
    reason: str
    new_size: Optional[str] = None


def parse_duration(text: str) -> timedelta:
    m = re.fullmatch(r"\s*(\d+)\s*([smhd]?)\s*", str(text))
    if not m:
        raise ValueError(f"not a duration: {text!r}")
    n, unit = int(m.group(1)), m.group(2) or "s"
    field = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[unit]
    return timedelta(**{field: n})


def _step(requested: int, increase: str) -> int:
    increase = increase.strip()
    if increase.endswith("%"):
        step = int(requested * float(increase[:-1]) / 100)
    else:
        step = to_bytes(increase)
    return max(step, MIN_STEP)


def decide(pvc: PVC, usage: Optional[Usage], now: datetime, defaults: Defaults = Defaults()) -> Decision:
    a = pvc.annotations or {}
    if a.get(ENABLED, "").lower() != "true":
        return Decision(False, "not-enabled")
    if not pvc.expandable:
        return Decision(False, "storageclass-not-expandable")
    # A resize is still running if the request is bigger than the real volume, or the
    # filesystem has not caught up yet. Acting now is how naive resizers grow a disk
    # again and again on every loop while df still shows the old size.
    if pvc.resizing or (pvc.capacity_bytes is not None and pvc.requested_bytes > pvc.capacity_bytes):
        return Decision(False, "resize-in-progress")
    if usage is None or usage.capacity_bytes <= 0:
        return Decision(False, "no-stats")

    threshold = float(a.get(THRESHOLD, defaults.threshold))
    if usage.percent < threshold:
        return Decision(False, "below-threshold")

    last = a.get(LAST_RESIZE)
    if last:
        last_at = datetime.fromisoformat(last.replace("Z", "+00:00"))
        if now - last_at < parse_duration(a.get(COOLDOWN, defaults.cooldown)):
            return Decision(False, "cooldown")

    max_bytes = to_bytes(a.get(MAX_SIZE, defaults.max_size))
    if pvc.requested_bytes >= max_bytes:
        return Decision(False, "at-max-size")

    new_bytes = min(pvc.requested_bytes + _step(pvc.requested_bytes, a.get(INCREASE, defaults.increase)), max_bytes)
    new_size = to_gi(new_bytes)
    if to_bytes(new_size) > max_bytes:  # rounding up to whole Gi must not cross the ceiling
        new_size = to_gi(max_bytes - (max_bytes % GI)) if max_bytes >= GI else None
    if not new_size or to_bytes(new_size) <= pvc.requested_bytes:
        return Decision(False, "at-max-size")
    return Decision(True, f"usage {usage.percent:.1f}% >= {threshold:g}%", new_size)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
