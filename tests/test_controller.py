import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from pvc_resizer.controller import Controller
from pvc_resizer.policy import ENABLED, LAST_RESIZE, Usage
from pvc_resizer.quantity import GI
from pvc_resizer.stats import KubeletStats

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def claim(name, size="20Gi", cap="20Gi", sc="managed-csi", enabled=True, conditions=None):
    ann = {ENABLED: "true"} if enabled else {}
    return NS(metadata=NS(name=name, namespace="db", annotations=ann, uid=f"uid-{name}"),
              spec=NS(resources=NS(requests={"storage": size}), storage_class_name=sc),
              status=NS(capacity={"storage": cap}, conditions=conditions or []))


class FakeCore:
    def __init__(self, claims):
        self.claims, self.patches, self.events = claims, [], []

    def list_persistent_volume_claim_for_all_namespaces(self):
        return NS(items=self.claims)

    def patch_namespaced_persistent_volume_claim(self, name, ns, body):
        self.patches.append((ns, name, body))

    def create_namespaced_event(self, ns, ev):
        self.events.append((ns, ev.reason, ev.message))


class FakeStorage:
    def read_storage_class(self, name):
        return NS(allow_volume_expansion=(name != "fixed"))


class FakeStats:
    def __init__(self, data):
        self.data = data

    def collect(self):
        return self.data


def usage(pct):
    return Usage(int(20 * GI * pct / 100), 20 * GI)


def test_resizes_only_full_opted_in_claims():
    core = FakeCore([claim("full"), claim("calm"), claim("not-mine", enabled=False), claim("fixed-sc", sc="fixed")])
    stats = FakeStats({("db", "full"): usage(91), ("db", "calm"): usage(40),
                       ("db", "not-mine"): usage(99), ("db", "fixed-sc"): usage(99)})
    res = Controller(core, FakeStorage(), stats).run_once(NOW)
    assert [p[1] for p in core.patches] == ["full"]
    ns, name, body = core.patches[0]
    assert body["spec"]["resources"]["requests"]["storage"] == "24Gi"
    assert body["metadata"]["annotations"][LAST_RESIZE] == "2026-12-09T12:00:00Z"
    assert res["db/calm"].reason == "below-threshold"
    assert res["db/fixed-sc"].reason == "storageclass-not-expandable"
    assert "db/not-mine" not in res
    assert core.events[0][1] == "Expanding"


def test_dry_run_changes_nothing():
    core = FakeCore([claim("full")])
    Controller(core, FakeStorage(), FakeStats({("db", "full"): usage(95)}), dry_run=True).run_once(NOW)
    assert core.patches == [] and core.events == []


def test_resize_condition_blocks_a_second_expansion():
    cond = [NS(type="FileSystemResizePending", status="True")]
    core = FakeCore([claim("full", conditions=cond)])
    res = Controller(core, FakeStorage(), FakeStats({("db", "full"): usage(95)})).run_once(NOW)
    assert core.patches == [] and res["db/full"].reason == "resize-in-progress"


def test_max_size_warning_is_rate_limited():
    c = claim("capped", size="20Gi")
    c.metadata.annotations["pvc-resizer.techieowl.io/max-size"] = "20Gi"
    core = FakeCore([c])
    ctl = Controller(core, FakeStorage(), FakeStats({("db", "capped"): usage(97)}))
    ctl.run_once(NOW)
    ctl.run_once(NOW)
    assert [e[1] for e in core.events] == ["MaxSizeReached"]


def test_kubelet_summary_parsing():
    summary = {"pods": [{"volume": [
        {"name": "data", "pvcRef": {"name": "data-0", "namespace": "db"}, "usedBytes": 15 * GI, "capacityBytes": 20 * GI},
        {"name": "tmp", "usedBytes": 1, "capacityBytes": 2},  # emptyDir: no pvcRef, ignored
    ]}]}
    core = NS(list_node=lambda: NS(items=[NS(metadata=NS(name="node-1"))]),
              connect_get_node_proxy_with_path=lambda n, p: json.dumps(summary))
    got = KubeletStats(core).collect()
    assert got == {("db", "data-0"): Usage(15 * GI, 20 * GI)}
    assert round(got[("db", "data-0")].percent) == 75
