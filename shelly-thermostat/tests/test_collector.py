from shelly_thermostat.collector import Collector, CollectorConfig, Throttle
from shelly_thermostat.config import Broker, Topics
from shelly_thermostat.store import Store

T = Topics("ht", "plug")


class FakeClient:
    def __init__(self): self.on_connect = self.on_message = None


def make(tmp_path):
    cfg = CollectorConfig(Broker("h", 8883, "u", "p", "u", "p"), T, str(tmp_path / "c.db"), 10.0, 300.0, False)
    return Collector(cfg, client=FakeClient())


def kinds(c):
    return [(k, v) for _, _, k, v in c.store.since(0)]


def test_sensor_readings_stored_and_duplicates_dropped(tmp_path):
    c = make(tmp_path)
    c.handle("ht/status/temperature:0", '{"tC":18.5}', now=1000)
    c.handle("ht/events/rpc", '{"params":{"temperature:0":{"tC":18.5}}}', now=1001)   # same wake, duplicate
    c.handle("ht/status/humidity:0", '{"rh":55}', now=1001)
    assert kinds(c) == [("temp", 18.5), ("hum", 55.0)]


def test_plug_meter_is_rate_limited_but_switching_is_captured(tmp_path):
    c = make(tmp_path)
    msg = lambda out, p: f'{{"output":{out},"apower":{p},"current":{p/230}}}'   # noqa: E731
    c.handle("plug/status/switch:0", msg("true", 1000), now=1000)       # first: plug + power + current
    c.handle("plug/status/switch:0", msg("true", 1001), now=1003)       # 3 s later: nothing new
    c.handle("plug/status/switch:0", msg("true", 1002), now=1011)       # >10 s: meter values only
    c.handle("plug/status/switch:0", msg("false", 0), now=1012)         # switched off: everything
    got = kinds(c)
    assert got.count(("plug", 1.0)) == 1 and got.count(("plug", 0.0)) == 1
    assert [v for k, v in got if k == "power"] == [1000.0, 1002.0, 0.0]


def test_plug_heartbeat_row(tmp_path):
    c = make(tmp_path)
    c.handle("plug/status/switch:0", '{"output":true}', now=1000)
    c.handle("plug/status/switch:0", '{"output":true}', now=1100)       # unchanged, < 300 s
    c.handle("plug/status/switch:0", '{"output":true}', now=1400)       # heartbeat
    assert [k for k, _ in kinds(c)] == ["plug", "plug"]


def test_state_topics(tmp_path):
    c = make(tmp_path)
    c.handle("ht/online", "true", now=5)
    c.handle("plug/online", "false", now=6)
    c.handle("shelly-thermostat/mode", " ON ", now=7)
    c.handle("shelly-thermostat/status", '{"mode":"on"}', now=8)
    s = c.store.state_all()
    assert s["sensor_online"]["value"] == "true" and s["plug_online"]["value"] == "false"
    assert s["mode"]["value"] == "on" and s["status"]["value"] == '{"mode":"on"}'


def test_throttle_seeded_from_db_avoids_restart_duplicate():
    th = Throttle(seed={"plug": [1.0, 1000.0]})
    assert not th.should_store("plug", 1.0, 1100.0)
    assert th.should_store("plug", 0.0, 1100.0)
