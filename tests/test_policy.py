from datetime import datetime, timedelta, timezone

import pytest

from pvc_resizer.policy import (COOLDOWN, ENABLED, INCREASE, LAST_RESIZE, MAX_SIZE, PVC, THRESHOLD, Usage,
                                decide, parse_duration)
from pvc_resizer.quantity import GI, to_bytes, to_gi

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def pvc(size="20Gi", capacity="20Gi", resizing=False, expandable=True, **ann):
    annotations = {ENABLED: "true"}
    annotations.update(ann)
    return PVC("db", "data-0", to_bytes(size), to_bytes(capacity) if capacity else None, resizing, expandable, annotations)


def used(pct, size_gi=20):
    cap = size_gi * GI
    return Usage(int(cap * pct / 100), cap)


@pytest.mark.parametrize("q,expected", [("20Gi", 20 * GI), ("1Ti", 1024 * GI), ("500M", 500 * 10**6),
                                        ("1.5Gi", int(1.5 * GI)), ("1073741824", GI)])
def test_quantities(q, expected):
    assert to_bytes(q) == expected


def test_to_gi_rounds_up():
    assert to_gi(GI + 1) == "2Gi"


def test_duration():
    assert parse_duration("15m") == timedelta(minutes=15)
    assert parse_duration("300") == timedelta(seconds=300)


def test_opt_in_only():
    p = PVC("db", "x", 20 * GI, 20 * GI, False, True, {})
    assert decide(p, used(99), NOW).reason == "not-enabled"


def test_below_threshold_is_left_alone():
    assert decide(pvc(), used(79), NOW).reason == "below-threshold"


def test_grows_by_twenty_percent_by_default():
    d = decide(pvc(), used(85), NOW)
    assert d.resize and d.new_size == "24Gi"


def test_never_grows_by_less_than_1gi():
    d = decide(pvc(size="2Gi", capacity="2Gi"), used(90, 2), NOW)
    assert d.new_size == "3Gi"


def test_absolute_step():
    d = decide(pvc(**{INCREASE: "10Gi"}), used(90), NOW)
    assert d.new_size == "30Gi"


def test_custom_threshold():
    assert not decide(pvc(**{THRESHOLD: "95"}), used(90), NOW).resize


def test_regression_no_second_resize_while_first_is_running():
    """The old operator added 10Gi on every loop while df still showed the old size."""
    in_flight = pvc(size="24Gi", capacity="20Gi")  # requested 24Gi, volume still 20Gi
    assert decide(in_flight, used(90), NOW).reason == "resize-in-progress"
    assert decide(pvc(resizing=True), used(90), NOW).reason == "resize-in-progress"


def test_cooldown():
    recent = (NOW - timedelta(minutes=5)).isoformat()
    assert decide(pvc(**{LAST_RESIZE: recent}), used(90), NOW).reason == "cooldown"
    old = (NOW - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    assert decide(pvc(**{LAST_RESIZE: old}), used(90), NOW).resize
    assert decide(pvc(**{LAST_RESIZE: old, COOLDOWN: "1h"}), used(90), NOW).reason == "cooldown"


def test_max_size_caps_the_step_and_then_stops():
    d = decide(pvc(**{MAX_SIZE: "22Gi"}), used(90), NOW)
    assert d.new_size == "22Gi"
    at_cap = pvc(size="22Gi", capacity="22Gi", **{MAX_SIZE: "22Gi"})
    assert decide(at_cap, used(95, 22), NOW).reason == "at-max-size"


def test_storage_class_must_allow_expansion():
    assert decide(pvc(expandable=False), used(95), NOW).reason == "storageclass-not-expandable"


def test_missing_stats():
    assert decide(pvc(), None, NOW).reason == "no-stats"
