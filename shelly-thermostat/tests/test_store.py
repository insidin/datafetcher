import time

from shelly_thermostat.store import Store, periods, thin


def test_history_cursor_is_gapless(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.add("temp", 18.0)
    s.add("temp", 19.0, ts=1.0)                       # ancient: outside the window
    cursor, series = s.history(24)
    assert [v for _, v in series["temp"]] == [18.0]
    s.add("temp", 20.0)                               # arrives after the history call
    rows = s.since(cursor)
    assert [(k, v) for _, _, k, v in rows] == [("temp", 20.0)]
    assert s.since(rows[-1][0]) == []


def test_state_roundtrip_and_overwrite(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.set_state("mode", "on", 1.0)
    s.set_state("mode", "off", 2.0)
    assert s.state_all() == {"mode": {"value": "off", "ts": 2.0}}


def test_last_values(tmp_path):
    s = Store(str(tmp_path / "l.db"))
    s.add("temp", 17.0, ts=100.0)
    s.add("temp", 18.5, ts=200.0)
    s.add("hum", 60.0, ts=150.0)
    assert s.last_values() == {"temp": [18.5, 200.0], "hum": [60.0, 150.0]}


def test_thin_keeps_endpoints():
    pts = [[float(i), float(i)] for i in range(1000)]
    t = thin(pts, 100)
    assert len(t) == 100 and t[0] == pts[0] and t[-1] == pts[-1]
    assert thin(pts[:50], 100) == pts[:50]


def test_periods_collapse_and_clip():
    ps = periods([(50, 0), (100, 1), (110, 1), (200, 0), (210, 0), (300, 1)], since=80, now=400)
    assert ps == [{"on": False, "start": 80, "end": 100}, {"on": True, "start": 100, "end": 200},
                  {"on": False, "start": 200, "end": 300}, {"on": True, "start": 300, "end": 400}]


def test_store_periods_and_energy(tmp_path):
    s = Store(str(tmp_path / "p.db"))
    now = time.time()
    for dt, plug, e in ((-3000, 0, 10.0), (-2000, 1, 10.0), (-1000, 1, 15.0), (-500, 0, 18.0)):
        s.add("plug", plug, ts=now + dt)
        s.add("energy", e, ts=now + dt)
    r = s.periods(1)
    assert r["switch_ons"] == 1 and abs(r["on_seconds"] - 1500) < 5
    assert r["energy_wh"] == 8.0
