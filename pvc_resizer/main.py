"""Entry point: `python -m pvc_resizer`. Configuration comes from environment variables."""
import logging
import os
import signal
import time

from prometheus_client import start_http_server

from .controller import ERRORS, Controller
from .policy import Defaults, utcnow
from .stats import KubeletStats, PrometheusStats


def env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def main():
    logging.basicConfig(level=env("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from kubernetes import client, config
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()  # running on a laptop against the current kubectl context
    core, storage = client.CoreV1Api(), client.StorageV1Api()

    source = env("STATS_SOURCE", "kubelet")
    stats = PrometheusStats(env("PROMETHEUS_URL", "http://prometheus-operated.monitoring:9090")) if source == "prometheus" else KubeletStats(core)
    defaults = Defaults(threshold=float(env("DEFAULT_THRESHOLD", "80")), increase=env("DEFAULT_INCREASE", "20%"),
                        max_size=env("DEFAULT_MAX_SIZE", "1Ti"), cooldown=env("DEFAULT_COOLDOWN", "15m"))
    dry_run = env("DRY_RUN", "false").lower() == "true"
    interval = int(env("INTERVAL_SECONDS", "60"))
    ctl = Controller(core, storage, stats, defaults, dry_run)

    start_http_server(int(env("METRICS_PORT", "8000")))
    logging.info("pvc-resizer started: source=%s interval=%ss dry_run=%s defaults=%s", source, interval, dry_run, defaults)

    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    while not stopping:
        try:
            ctl.run_once(utcnow())
        except Exception:
            ERRORS.labels("loop").inc()
            logging.exception("reconcile pass failed")
        for _ in range(interval):
            if stopping:
                break
            time.sleep(1)
    logging.info("pvc-resizer stopped")


if __name__ == "__main__":
    main()
