"""Collector process: MQTT in, SQLite out. Nothing else.

Stores every reading of the H&T and the plug (throttled for chatty electrical values) plus the
latest non-numeric facts (device online flags, controller status/mode) and its own heartbeat.
"""
from __future__ import annotations

import json
import logging
import signal
import threading
import time
from dataclasses import dataclass

from .config import Broker, Topics, broker_from_env, db_path, env_bool, topics_from_env
from .mqttutil import connect_failed, make_client, start
from .parsing import parse_plug, parse_sensor
from .store import Store

log = logging.getLogger("collector")
FAST_KINDS = ("power", "current", "voltage", "energy")      # plug meter values: chatty


class Throttle:
    """Decides which readings are worth a row."""

    def __init__(self, min_interval: float = 10.0, plug_heartbeat: float = 300.0,
                 dedup_window: float = 5.0, seed: dict[str, list[float]] | None = None) -> None:
        self.min_interval, self.plug_heartbeat, self.dedup_window = min_interval, plug_heartbeat, dedup_window
        self.last: dict[str, tuple[float, float]] = {k: (ts, v) for k, (v, ts) in (seed or {}).items()}

    def should_store(self, kind: str, value: float, now: float, force: bool = False) -> bool:
        last = self.last.get(kind)
        if last is None:
            ok = True
        elif kind == "plug":                      # state changes always; otherwise a slow heartbeat
            ok = value != last[1] or now - last[0] >= self.plug_heartbeat
        elif kind in FAST_KINDS:                  # meter values: rate limit, unless the plug just switched
            ok = force or now - last[0] >= self.min_interval
        else:                                     # temp/hum/bat: sparse; only drop duplicate deliveries
            ok = value != last[1] or now - last[0] >= self.dedup_window
        if ok:
            self.last[kind] = (now, value)
        return ok


@dataclass(frozen=True)
class CollectorConfig:
    broker: Broker
    topics: Topics
    db_path: str
    min_interval: float
    plug_heartbeat: float
    log_messages: bool

    @classmethod
    def from_env(cls) -> "CollectorConfig":
        import os
        e = os.environ.get
        return cls(broker_from_env(), topics_from_env(), db_path(),
                   float(e("COLLECT_MIN_INTERVAL_SEC", 10)), float(e("PLUG_HEARTBEAT_SEC", 300)),
                   env_bool("LOG_MESSAGES", False))


class Collector:
    def __init__(self, cfg: CollectorConfig, store: Store | None = None, client=None) -> None:
        self.cfg = cfg
        self.store = store or Store(cfg.db_path)
        self.throttle = Throttle(cfg.min_interval, cfg.plug_heartbeat, seed=self.store.last_values())
        self.client = client or make_client("collector", cfg.broker.user, cfg.broker.password)
        self.client.on_connect = self._on_connect
        self.client.on_message = lambda _c, _ud, m: self.handle(m.topic, m.payload.decode(errors="replace"))
        self.stop = threading.Event()

    def _on_connect(self, c, _ud, _flags, rc, _props=None) -> None:
        if connect_failed(rc):
            log.error("MQTT connect failed: %s", rc)
            return
        t = self.cfg.topics
        c.subscribe([(f"{t.sensor_prefix}/#", 0), (f"{t.plug_prefix}/#", 0), (t.status, 0), (t.mode, 0)])
        log.info("connected, subscribed to %s/#, %s/#", t.sensor_prefix, t.plug_prefix)

    def handle(self, topic: str, payload: str, now: float | None = None) -> None:
        """Store one MQTT message (public so tests can drive it without a broker)."""
        now = now or time.time()
        t = self.cfg.topics
        if self.cfg.log_messages:
            log.info("rx %s %s", topic, payload[:200])
        if topic == t.status:
            self.store.set_state("status", payload, now)
        elif topic == t.mode:
            self.store.set_state("mode", payload.strip().lower(), now)
        else:
            for name, prefix, parse in (("sensor", t.sensor_prefix, parse_sensor),
                                        ("plug", t.plug_prefix, parse_plug)):
                if not topic.startswith(prefix + "/"):
                    continue
                sub = topic[len(prefix) + 1:]
                if sub == "online":
                    self.store.set_state(f"{name}_online", payload.strip().lower(), now)
                    return
                vals = parse(sub, payload)
                switched = False
                if "plug" in vals and self.throttle.should_store("plug", vals["plug"], now):
                    self.store.add("plug", vals["plug"], now)
                    switched = True
                for kind, v in vals.items():
                    if kind != "plug" and self.throttle.should_store(kind, v, now, force=switched):
                        self.store.add(kind, v, now)
                return

    def run(self) -> None:
        start(self.client, self.cfg.broker)
        while not self.stop.wait(30):
            self.store.set_state("hb:collector", json.dumps({"connected": self.client.is_connected()}))
        self.client.loop_stop()
        self.client.disconnect()


def main() -> None:
    c = Collector(CollectorConfig.from_env())
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: c.stop.set())
    c.run()
