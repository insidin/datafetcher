"""Night-tariff heating policy (pure functions + env loader)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

from .config import env_bool, hhmm


@dataclass(frozen=True)
class Policy:
    night_on_below: float = 19.0
    night_off_above: float = 20.0
    day_action: str = "off"          # what 'auto' does outside the night window: off | ignore
    night_start: dtime = dtime(22, 0)
    night_end: dtime = dtime(6, 0)
    night_on_weekends: bool = True
    stale_sec: int = 3600


def is_night(now: datetime, p: Policy) -> bool:
    """Night tariff: [night_start, night_end), wrapping midnight; whole weekend if enabled."""
    if p.night_on_weekends and now.weekday() >= 5:
        return True
    t = now.time()
    if p.night_start <= p.night_end:
        return p.night_start <= t < p.night_end
    return t >= p.night_start or t < p.night_end


def decide(temp: float | None, age_sec: float | None, plug_on: bool | None,
           now: datetime, p: Policy, mode: str = "auto") -> tuple[bool | None, str]:
    """Return (desired plug state or None for 'leave as is', reason)."""
    if mode == "on":
        return True, "mode=on"
    if mode == "off":
        return False, "mode=off"
    if not is_night(now, p):
        return (False, "day: heating disabled") if p.day_action == "off" else (None, "day: ignored")
    if temp is None or age_sec is None or age_sec > p.stale_sec:
        return False, "night: stale/no temperature, fail-safe off"
    if temp < p.night_on_below:
        return True, f"night: {temp:.1f} < {p.night_on_below}"
    if temp > p.night_off_above:
        return False, f"night: {temp:.1f} > {p.night_off_above}"
    return None, f"night: {temp:.1f} within [{p.night_on_below}, {p.night_off_above}]"


def policy_from_env() -> Policy:
    e = os.environ.get
    p = Policy(
        night_on_below=float(e("NIGHT_ON_BELOW", 19.0)),
        night_off_above=float(e("NIGHT_OFF_ABOVE", 20.0)),
        night_start=hhmm(e("NIGHT_START", "22:00")),
        night_end=hhmm(e("NIGHT_END", "06:00")),
        night_on_weekends=env_bool("NIGHT_ON_WEEKENDS", True),
        stale_sec=int(e("STALE_SEC", 3600)),
        day_action=e("DAY_ACTION", "off").lower(),
    )
    if p.night_on_below > p.night_off_above:
        raise RuntimeError("NIGHT_ON_BELOW must be <= NIGHT_OFF_ABOVE")
    if p.day_action not in ("off", "ignore"):
        raise RuntimeError("DAY_ACTION must be off or ignore")
    return p


def tz_from_env() -> ZoneInfo:
    return ZoneInfo(os.environ.get("TZ_NAME", "Europe/Brussels"))
