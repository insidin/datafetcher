"""Environment parsing shared by all roles. Each role reads only what it needs."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time as dtime

CONTROL_PREFIX = "shelly-thermostat"          # topics we own: <prefix>/mode, <prefix>/status
MODES = ("auto", "on", "off")


def req(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise RuntimeError(f"missing required env var {name}")
    return v


def env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


@dataclass(frozen=True)
class Broker:
    host: str
    port: int
    user: str
    password: str
    wuser: str          # writer login (publishes); falls back to the reader login
    wpassword: str

    @property
    def separate_writer(self) -> bool:
        return (self.wuser, self.wpassword) != (self.user, self.password)


def broker_from_env() -> Broker:
    e = os.environ.get
    user, pw = req("MQTT_USERNAME"), req("MQTT_PASSWORD")
    return Broker(host=req("MQTT_HOST"), port=int(e("MQTT_PORT", 8883)), user=user, password=pw,
                  wuser=e("MQTT_WRITER_USERNAME") or user, wpassword=e("MQTT_WRITER_PASSWORD") or pw)


@dataclass(frozen=True)
class Topics:
    sensor_prefix: str   # Shelly H&T, e.g. shellyhtg3-80b54e338948
    plug_prefix: str     # Shelly plug, e.g. shellyplugsg3-e4b063e59f78

    @property
    def mode(self) -> str:
        return f"{CONTROL_PREFIX}/mode"

    @property
    def status(self) -> str:
        return f"{CONTROL_PREFIX}/status"

    @property
    def plug_command(self) -> str:
        return f"{self.plug_prefix}/command/switch:0"


def topics_from_env() -> Topics:
    return Topics(sensor_prefix=req("SENSOR_PREFIX"), plug_prefix=req("PLUG_PREFIX"))


def db_path() -> str:
    return os.environ.get("DB_PATH", "thermostat.db")
