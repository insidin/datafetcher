import json
from datetime import datetime
from zoneinfo import ZoneInfo

from shelly_thermostat.config import Broker, Topics
from shelly_thermostat.controller import Controller, ControllerConfig
from shelly_thermostat.policy import Policy
from shelly_thermostat.store import Store

TZ = ZoneInfo("Europe/Brussels")
T = Topics("ht", "plug")
NIGHT = datetime(2026, 11, 25, 23, 0, tzinfo=TZ).timestamp()
NOON = datetime(2026, 11, 25, 12, 0, tzinfo=TZ).timestamp()


class FakeInfo:
    rc, mid = 0, 1
    def wait_for_publish(self, timeout=None): pass
    def is_published(self): return True


class FakeClient:
    def __init__(self, connected=True):
        self.sent, self.connected = [], connected
        self.on_connect = self.on_message = self.on_publish = None
    def is_connected(self): return self.connected
    def publish(self, topic, payload, qos=0, retain=False):
        self.sent.append((topic, payload, retain))
        if self.on_publish:
            self.on_publish(self, None, 1, None)          # broker PUBACK
        return FakeInfo()


def make(tmp_path, dry_run=False, connected=True, store=None):
    cfg = ControllerConfig(Broker("h", 8883, "u", "p", "u", "p"), T, Policy(), TZ, str(tmp_path / "c.db"),
                           120, dry_run, False)
    cl = FakeClient(connected)
    c = Controller(cfg, store=store or Store(cfg.db_path), reader=cl, writer=cl)
    c.async_manual = False                                # deterministic tests
    return c, cl


def cmds(cl):
    return [(t, p) for t, p, _ in cl.sent if t == "plug/command/switch:0"]


def statuses(cl):
    return [json.loads(p) for t, p, _ in cl.sent if t == "shelly-thermostat/status"]


def test_cold_night_turns_plug_on_and_reports_status(tmp_path):
    c, cl = make(tmp_path)
    c.handle("ht/status/temperature:0", '{"tC":17.0}', now=NIGHT)
    assert cmds(cl) == [("plug/command/switch:0", "on")]
    st = statuses(cl)[-1]
    assert st["night"] and st["last_command"]["cmd"] == "on" and st["last_command"]["ok"]
    assert all(r for t, _, r in cl.sent if t == "shelly-thermostat/status")      # retained


def test_day_keeps_plug_off(tmp_path):
    c, cl = make(tmp_path)
    c.handle("plug/status/switch:0", '{"output":true}', now=NOON)
    assert cmds(cl) == [("plug/command/switch:0", "off")]


def test_manual_mode_bypasses_throttle_and_resends(tmp_path):
    c, cl = make(tmp_path)
    c.last_switch = NOON                                        # automatic switch just happened
    c.plug_on = False
    c.handle("shelly-thermostat/mode", "on", now=NOON + 1)
    assert cmds(cl) == [("plug/command/switch:0", "on")]
    c.plug_on = True
    c.handle("shelly-thermostat/mode", "on", now=NOON + 2)      # already on: manual still re-sends
    assert len(cmds(cl)) == 2


def test_auto_throttled_but_mode_change_is_not(tmp_path):
    c, cl = make(tmp_path)
    c.plug_on = False
    c.handle("ht/status/temperature:0", '{"tC":17.0}', now=NIGHT)
    assert len(cmds(cl)) == 1
    c.handle("ht/status/temperature:0", '{"tC":16.0}', now=NIGHT + 10)   # still wants on, plug not yet reporting
    assert len(cmds(cl)) == 1                                            # throttled (120 s)


def test_invalid_mode_ignored(tmp_path):
    c, cl = make(tmp_path)
    c.handle("shelly-thermostat/mode", "banana", now=NOON)
    assert c.mode == "auto" and cl.sent == []


def test_dry_run_reports_not_sent(tmp_path):
    c, cl = make(tmp_path, dry_run=True)
    c.handle("shelly-thermostat/mode", "on", now=NOON)
    assert cmds(cl) == []
    lc = statuses(cl)[-1]["last_command"]
    assert not lc["ok"] and "DRY_RUN" in lc["detail"]


def test_disconnected_writer_reports_failure(tmp_path):
    c, cl = make(tmp_path, connected=False)
    c.handle("shelly-thermostat/mode", "off", now=NOON)
    assert c.last_command["ok"] is False and "not connected" in c.last_command["detail"]


def test_status_published_on_change_not_every_message(tmp_path):
    c, cl = make(tmp_path)
    c.handle("ht/status/temperature:0", '{"tC":19.5}', now=NIGHT)        # in band, no command
    n = len(statuses(cl))
    c.handle("plug/status/switch:0", '{"output":false,"apower":0}', now=NIGHT + 5)   # plug state changes -> new status
    c.handle("plug/status/switch:0", '{"output":false,"apower":0}', now=NIGHT + 10)  # nothing changed
    assert len(statuses(cl)) == n + 1


def test_restart_restores_last_readings(tmp_path):
    s = Store(str(tmp_path / "r.db"))
    s.add("temp", 18.5, ts=1000.0)
    s.add("plug", 1.0, ts=1000.0)
    c, _ = make(tmp_path, store=s)
    assert c.temp == 18.5 and c.temp_ts == 1000.0 and c.plug_on is True


def test_manual_command_reports_broker_ack_when_async(tmp_path):
    import time
    c, cl = make(tmp_path)
    c.async_manual = True
    c.handle("shelly-thermostat/mode", "on", now=NOON)
    deadline = time.time() + 5
    while not c.last_command and time.time() < deadline:
        time.sleep(0.02)
    assert c.last_command["ok"] and c.last_command["detail"] == "acknowledged by broker"
