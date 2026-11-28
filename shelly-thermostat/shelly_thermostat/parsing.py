"""Pure parsers for Shelly MQTT payloads."""
from __future__ import annotations

import json


def _json(payload: str) -> dict:
    try:
        j = json.loads(payload)
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def parse_sensor(sub: str, payload: str) -> dict[str, float]:
    """H&T message (status/* or events/rpc) -> {temp (°C), hum (%), bat (%)}."""
    j = _json(payload)
    if sub == "events/rpc":
        j = j.get("params") or {}
        t, h, b = j.get("temperature:0", {}), j.get("humidity:0", {}), j.get("devicepower:0", {})
    elif sub == "status/temperature:0":
        t, h, b = j, {}, {}
    elif sub == "status/humidity:0":
        t, h, b = {}, j, {}
    elif sub == "status/devicepower:0":
        t, h, b = {}, {}, j
    else:
        return {}
    out = {"temp": t.get("tC"), "hum": h.get("rh"), "bat": (b.get("battery") or {}).get("percent")}
    return {k: float(v) for k, v in out.items() if v is not None}


def parse_plug(sub: str, payload: str) -> dict[str, float]:
    """Plug message -> {plug 0/1, power W, voltage V, current A, energy Wh (cumulative)}."""
    j = _json(payload)
    if sub == "events/rpc":
        j = (j.get("params") or {}).get("switch:0") or {}
    elif sub != "status/switch:0":
        return {}
    out: dict[str, float] = {}
    if j.get("output") is not None:
        out["plug"] = 1.0 if j["output"] else 0.0
    for key, name in (("apower", "power"), ("voltage", "voltage"), ("current", "current")):
        if j.get(key) is not None:
            out[name] = float(j[key])
    if (j.get("aenergy") or {}).get("total") is not None:
        out["energy"] = float(j["aenergy"]["total"])
    return out
