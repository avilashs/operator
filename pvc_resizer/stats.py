"""Where volume usage comes from. No `kubectl exec` and no `df` inside your containers:
the kubelet already measures every mounted PVC, so we read its numbers.

Two sources:
  * kubelet  - the node's /stats/summary endpoint through the API server (needs nodes/proxy: get)
  * prometheus - kubelet_volume_stats_* series you probably already scrape (needs only an HTTP URL)
"""
import json
import logging
import urllib.parse
import urllib.request
from typing import Dict, Tuple

from .policy import Usage

log = logging.getLogger(__name__)
Key = Tuple[str, str]  # (namespace, pvc name)


class KubeletStats:
    def __init__(self, core_api):
        self.core = core_api

    def collect(self) -> Dict[Key, Usage]:
        out: Dict[Key, Usage] = {}
        for node in self.core.list_node().items:
            name = node.metadata.name
            try:
                raw = self.core.connect_get_node_proxy_with_path(name, "stats/summary")
            except Exception as exc:  # one unreachable node must not stop the others
                log.warning("stats from node %s failed: %s", name, exc)
                continue
            summary = json.loads(raw) if isinstance(raw, str) else raw
            for pod in summary.get("pods", []):
                for vol in pod.get("volume", []) or []:
                    ref = vol.get("pvcRef")
                    if not ref or "usedBytes" not in vol or not vol.get("capacityBytes"):
                        continue
                    out[(ref["namespace"], ref["name"])] = Usage(int(vol["usedBytes"]), int(vol["capacityBytes"]))
        return out


class PrometheusStats:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout

    def _query(self, promql: str) -> Dict[Key, float]:
        url = f"{self.base}/api/v1/query?" + urllib.parse.urlencode({"query": promql})
        with urllib.request.urlopen(url, timeout=self.timeout) as resp:
            body = json.load(resp)
        res = {}
        for r in body.get("data", {}).get("result", []):
            m = r["metric"]
            if "namespace" in m and "persistentvolumeclaim" in m:
                res[(m["namespace"], m["persistentvolumeclaim"])] = float(r["value"][1])
        return res

    def collect(self) -> Dict[Key, Usage]:
        used = self._query("max by (namespace, persistentvolumeclaim) (kubelet_volume_stats_used_bytes)")
        cap = self._query("max by (namespace, persistentvolumeclaim) (kubelet_volume_stats_capacity_bytes)")
        return {k: Usage(int(used[k]), int(cap[k])) for k in used if cap.get(k)}
