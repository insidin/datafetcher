"""Controller process: decides whether the plug should heat and commands it over MQTT.

Consumes: H&T + plug topics and <control>/mode.   Publishes: <plug>/command/switch:0 and a
retained <control>/status (on change, and at least every 60 s as a heartbeat).
It does not serve HTTP and does not write the database (it only reads the last stored values
at startup so a restart doesn't forget the latest reading).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import MODES, Broker, Topics, broker_from_env, db_path, env_bool, topics_from_env
from .mqttutil import Publisher, connect_failed, make_client, start
from .parsing import parse_plug, parse_sensor
from .policy import Policy, decide, is_night, policy_from_env, tz_from_env
from .store import Store

log = logging.getLogger("controller")
STATUS_HEARTBEAT = 60.0


@dataclass(frozen=True)
class ControllerConfig:
    broker: Broker
    topics: Topics
    policy: Policy
    tz: ZoneInfo
    db_path: str
    min_switch_interval: int
    dry_run: bool
    log_messages: bool

    @classmethod
    def from_env(cls) -> "ControllerConfig":
        return cls(broker_from_env(), topics_from_env(), policy_from_env(), tz_from_env(), db_path(),
                   int(os.environ.get("MIN_SWITCH_INTERVAL_SEC", 120)),
                   env_bool("DRY_RUN", False), env_bool("LOG_MESSAGES", False))


class Controller:
    def __init__(self, cfg: ControllerConfig, store: Store | None = None, reader=None, writer=None) -> None:
        self.cfg = cfg
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.mode = "auto"
        self.temp: float | None = None
        self.temp_ts: float | None = None
        self.plug_on: bool | None = None
        self.last_switch = 0.0
        self.last_command: dict = {}
        self.async_manual = True      # manual commands run off the MQTT callback thread (tests: False)
        self._last_core: dict | None = None
        self._last_pub = 0.0
        # last known readings survive a restart (their real age still drives the stale check)
        last = (store or Store(cfg.db_path)).last_values()
        if "temp" in last:
            self.temp, self.temp_ts = last["temp"]
        if "plug" in last:
            self.plug_on = bool(last["plug"][0])
        b = cfg.broker
        self.reader = reader or make_client("controller", b.user, b.password)
        if writer is not None:
            self.writer = writer
        elif b.separate_writer:
            self.writer = make_client("controller-w", b.wuser, b.wpassword)
        else:
            self.writer = self.reader
        self.pub = Publisher(self.writer)
        self.reader.on_connect = self._on_connect
        self.reader.on_message = lambda _c, _ud, m: self.handle(m.topic, m.payload.decode(errors="replace"))

    def _on_connect(self, c, _ud, _flags, rc, _props=None) -> None:
        if connect_failed(rc):
            log.error("MQTT connect failed: %s", rc)
            return
        t = self.cfg.topics
        c.subscribe([(f"{t.sensor_prefix}/#", 0), (f"{t.plug_prefix}/#", 0), (t.mode, 0)])
        log.info("connected, subscribed")

    def handle(self, topic: str, payload: str, now: float | None = None) -> None:
        now = now or time.time()
        t = self.cfg.topics
        if self.cfg.log_messages:
            log.info("rx %s %s", topic, payload[:200])
        force = ignore_throttle = relevant = False
        with self.lock:
            if topic == t.mode:
                m = payload.strip().lower()
                if m not in MODES:
                    return
                self.mode = m
                relevant = ignore_throttle = True
                force = m != "auto"            # manual on/off: send even if the plug already says so
                log.info("mode -> %s", m)
            elif topic.startswith(t.sensor_prefix + "/"):
                v = parse_sensor(topic[len(t.sensor_prefix) + 1:], payload)
                if "temp" in v:
                    self.temp, self.temp_ts, relevant = v["temp"], now, True
            elif topic.startswith(t.plug_prefix + "/"):
                v = parse_plug(topic[len(t.plug_prefix) + 1:], payload)
                if "plug" in v:
                    self.plug_on, relevant = bool(v["plug"]), True
        if not relevant:
            return
        if topic == t.mode and self.async_manual:
            # Off the paho callback thread we may block for the broker's PUBACK, so the status
            # (and the dashboard) can report "acknowledged by broker" rather than just "queued".
            threading.Thread(target=self.evaluate, daemon=True, name="manual-command",
                             kwargs=dict(now_epoch=now, force_send=force, ignore_throttle=True, wait=True)).start()
        else:
            self.evaluate(now, force_send=force, ignore_throttle=ignore_throttle)

    def evaluate(self, now_epoch: float | None = None, force_send: bool = False,
                 ignore_throttle: bool = False, wait: bool = False) -> dict | None:
        now_epoch = now_epoch or time.time()
        cfg = self.cfg
        with self.lock:
            now = datetime.fromtimestamp(now_epoch, cfg.tz)
            age = now_epoch - self.temp_ts if self.temp_ts else None
            want, reason = decide(self.temp, age, self.plug_on, now, cfg.policy, self.mode)
            throttled = now_epoch - self.last_switch < cfg.min_switch_interval and not ignore_throttle
            send = want is not None and (force_send or (want != self.plug_on and not throttled))
            if send and not cfg.dry_run:
                self.last_switch = now_epoch
        result = None
        if send:
            cmd = "on" if want else "off"
            if cfg.dry_run:
                log.info("switch %s (%s) [dry-run, NOT sent]", cmd, reason)
                result = {"cmd": cmd, "ok": False, "detail": "DRY_RUN is enabled: command not sent"}
            else:
                ok, detail = self.pub.publish(cfg.topics.plug_command, cmd, wait=wait)
                log.info("switch %s (%s): %s", cmd, reason, detail)
                result = {"cmd": cmd, "ok": ok, "detail": detail}
            result["ts"] = now_epoch
            self.last_command = result
        self._publish_status(now_epoch, now, want, reason)
        return result

    def _publish_status(self, now_epoch: float, now: datetime, want, reason: str) -> None:
        p = self.cfg.policy
        with self.lock:
            core = {"temp": self.temp, "temp_ts": self.temp_ts, "plug_on": self.plug_on, "mode": self.mode,
                    "night": is_night(now, p), "on_below": p.night_on_below, "off_above": p.night_off_above,
                    "want": want, "reason": reason, "dry_run": self.cfg.dry_run,
                    "last_command": dict(self.last_command)}
            if core == self._last_core and now_epoch - self._last_pub < STATUS_HEARTBEAT:
                return
            self._last_core, self._last_pub = core, now_epoch
        status = {**core, "epoch": now_epoch, "ts": now.isoformat()}
        self.pub.publish(self.cfg.topics.status, json.dumps(status), retain=True)

    def run(self) -> None:
        start(self.reader, self.cfg.broker)
        if self.writer is not self.reader:
            start(self.writer, self.cfg.broker)
        while not self.stop.wait(30):         # periodic: stale data, tariff change, status heartbeat
            self.evaluate()
        for c in {id(self.reader): self.reader, id(self.writer): self.writer}.values():
            c.loop_stop()
            c.disconnect()


def main() -> None:
    c = Controller(ControllerConfig.from_env())
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: c.stop.set())
    c.run()
