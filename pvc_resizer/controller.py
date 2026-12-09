"""One reconcile pass: read every opted-in PVC, ask the policy, and grow the ones that need it."""
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

from prometheus_client import Counter, Gauge

from .policy import ENABLED, LAST_RESIZE, PVC, Decision, Defaults, decide
from .quantity import to_bytes

log = logging.getLogger(__name__)

USAGE = Gauge("pvc_resizer_usage_percent", "Filesystem usage of a managed PVC", ["namespace", "pvc"])
SIZE = Gauge("pvc_resizer_requested_bytes", "Requested size of a managed PVC", ["namespace", "pvc"])
RESIZES = Counter("pvc_resizer_resizes_total", "PVC expansions requested", ["namespace", "pvc", "result"])
SKIPS = Counter("pvc_resizer_skips_total", "Passes that left a managed PVC alone, by reason", ["reason"])
ERRORS = Counter("pvc_resizer_errors_total", "Errors while reconciling", ["stage"])

RESIZING_CONDITIONS = {"Resizing", "FileSystemResizePending", "ControllerResizeInProgress", "NodeResizePending", "NodeResizeInProgress"}


class Controller:
    def __init__(self, core_api, storage_api, stats, defaults: Defaults = Defaults(), dry_run: bool = False):
        self.core, self.storage, self.stats = core_api, storage_api, stats
        self.defaults, self.dry_run = defaults, dry_run
        self._sc_cache: Dict[str, bool] = {}
        self._warned: Dict[str, datetime] = {}

    def _expandable(self, sc_name: Optional[str]) -> bool:
        if not sc_name:
            return False
        if sc_name not in self._sc_cache:
            sc = self.storage.read_storage_class(sc_name)
            self._sc_cache[sc_name] = bool(sc.allow_volume_expansion)
        return self._sc_cache[sc_name]

    def _state(self, obj) -> PVC:
        status = obj.status
        cap = (status.capacity or {}).get("storage") if status else None
        conds = (status.conditions or []) if status else []
        return PVC(
            namespace=obj.metadata.namespace,
            name=obj.metadata.name,
            requested_bytes=to_bytes(obj.spec.resources.requests["storage"]),
            capacity_bytes=to_bytes(cap) if cap else None,
            resizing=any(c.type in RESIZING_CONDITIONS and c.status == "True" for c in conds),
            expandable=self._expandable(obj.spec.storage_class_name),
            annotations=dict(obj.metadata.annotations or {}),
        )

    def run_once(self, now: datetime) -> Dict[str, Decision]:
        try:
            usage = self.stats.collect()
        except Exception as exc:
            ERRORS.labels("stats").inc()
            log.error("could not collect volume stats: %s", exc)
            return {}
        results = {}
        for obj in self.core.list_persistent_volume_claim_for_all_namespaces().items:
            if (obj.metadata.annotations or {}).get(ENABLED, "").lower() != "true":
                continue
            key = f"{obj.metadata.namespace}/{obj.metadata.name}"
            try:
                pvc = self._state(obj)
                u = usage.get((pvc.namespace, pvc.name))
                if u:
                    USAGE.labels(pvc.namespace, pvc.name).set(round(u.percent, 2))
                SIZE.labels(pvc.namespace, pvc.name).set(pvc.requested_bytes)
                d = decide(pvc, u, now, self.defaults)
                results[key] = d
                if d.resize:
                    self._resize(obj, d, now)
                else:
                    SKIPS.labels(d.reason).inc()
                    last = self._warned.get(key)
                    if d.reason == "at-max-size" and u and (last is None or now - last > timedelta(hours=1)):
                        self._warned[key] = now  # at most one warning an hour per PVC
                        self._event(obj, "Warning", "MaxSizeReached", f"usage {u.percent:.1f}% but already at max-size; needs a human")
            except Exception as exc:
                ERRORS.labels("reconcile").inc()
                log.exception("reconcile %s failed: %s", key, exc)
        return results

    def _resize(self, obj, d: Decision, now: datetime):
        ns, name = obj.metadata.namespace, obj.metadata.name
        old = obj.spec.resources.requests["storage"]
        msg = f"{d.reason}: expanding {old} -> {d.new_size}"
        if self.dry_run:
            log.info("[dry-run] %s/%s %s", ns, name, msg)
            RESIZES.labels(ns, name, "dry-run").inc()
            return
        patch = {
            "metadata": {"annotations": {LAST_RESIZE: now.isoformat().replace("+00:00", "Z")}},
            "spec": {"resources": {"requests": {"storage": d.new_size}}},
        }
        try:
            self.core.patch_namespaced_persistent_volume_claim(name, ns, patch)
        except Exception:
            RESIZES.labels(ns, name, "failed").inc()
            raise
        RESIZES.labels(ns, name, "ok").inc()
        log.info("%s/%s %s", ns, name, msg)
        self._event(obj, "Normal", "Expanding", msg)

    def _event(self, obj, kind: str, reason: str, message: str):
        from kubernetes import client  # imported here so unit tests need no cluster libraries
        try:
            meta = obj.metadata
            self.core.create_namespaced_event(meta.namespace, client.CoreV1Event(
                metadata=client.V1ObjectMeta(generate_name=f"{meta.name}.pvc-resizer."),
                involved_object=client.V1ObjectReference(kind="PersistentVolumeClaim", namespace=meta.namespace,
                                                         name=meta.name, uid=meta.uid, api_version="v1"),
                type=kind, reason=reason, message=message,
                source=client.V1EventSource(component="pvc-resizer"),
                first_timestamp=datetime.now(timezone.utc), count=1))
        except Exception as exc:
            ERRORS.labels("event").inc()
            log.warning("event for %s/%s failed: %s", obj.metadata.namespace, obj.metadata.name, exc)
