import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from shelly_thermostat.api import make_server, sse
from shelly_thermostat.store import Store


@pytest.fixture
def server(tmp_path):
    store = Store(str(tmp_path / "a.db"))
    calls = []
    def publish_mode(m): calls.append(m); return True, "acknowledged by broker"
    srv = make_server("127.0.0.1", 0, store, publish_mode, poll_interval=0.05)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", store, calls
    srv.shutdown()


def get(url):
    return json.loads(urllib.request.urlopen(url, timeout=5).read())


def post(url, body, headers=None):
    r = urllib.request.Request(url, data=body, method="POST",
                               headers={"Content-Type": "application/json", **(headers or {})})
    try:
        return urllib.request.urlopen(r, timeout=5).status
    except urllib.error.HTTPError as e:
        return e.code


def read_events(resp, n, timeout=5):
    """Collect n (event, data, id) tuples from an SSE response."""
    out, ev, data, eid, end = [], None, None, None, time.time() + timeout
    while len(out) < n and time.time() < end:
        line = resp.readline().decode().rstrip("\n")
        if line.startswith("event:"): ev = line[6:].strip()
        elif line.startswith("data:"): data = json.loads(line[5:])
        elif line.startswith("id:"): eid = int(line[3:])
        elif line == "" and ev:
            out.append((ev, data, eid)); ev = data = eid = None
    return out


def test_sse_format():
    assert sse("sample", {"a": 1}, 7) == b'id: 7\nevent: sample\ndata: {"a":1}\n\n'


def test_history_bundle(server):
    base, store, _ = server
    store.add("temp", 18.5)
    store.set_state("status", json.dumps({"mode": "auto", "epoch": time.time()}))
    j = get(base + "/api/history?hours=1")
    assert j["series"]["temp"][0][1] == 18.5 and j["latest"]["temp"][0] == 18.5
    assert j["state"]["status"]["value"]["mode"] == "auto" and j["cursor"] == 1


def test_stream_resumes_from_history_cursor_without_gap_or_repeat(server):
    base, store, _ = server
    store.add("temp", 18.0)
    cursor = get(base + "/api/history")["cursor"]
    store.add("temp", 19.0)                                   # lands between history and stream
    resp = urllib.request.urlopen(f"{base}/api/stream?after={cursor}", timeout=5)
    store.add("hum", 55.0)                                    # lands after the stream is open
    evs = [e for e in read_events(resp, 2) if e[0] == "sample"]
    assert [(d["kind"], d["v"]) for _, d, _ in evs] == [("temp", 19.0), ("hum", 55.0)]
    assert [i for *_, i in evs] == [2, 3]


def test_stream_sends_state_and_honours_last_event_id(server):
    base, store, _ = server
    for v in (1.0, 2.0, 3.0):
        store.add("temp", v)
    store.set_state("mode", "on")
    req = urllib.request.Request(f"{base}/api/stream?after=0", headers={"Last-Event-ID": "2"})
    resp = urllib.request.urlopen(req, timeout=5)
    evs = read_events(resp, 2)
    kinds = {e[0] for e in evs}
    assert kinds == {"sample", "state"}
    sample = next(d for e, d, _ in evs if e == "sample")
    assert sample["v"] == 3.0                                 # header beat ?after=0


def test_mode_post(server):
    base, _, calls = server
    assert post(base + "/api/mode", b'{"mode":"on"}') == 200 and calls == ["on"]
    assert post(base + "/api/mode", b'{"mode":"x"}') == 400
    assert post(base + "/api/mode", b'{"mode":"off"}', {"Origin": "http://evil.example"}) == 403
    assert calls == ["on"]


def test_mode_disabled_without_publisher(tmp_path):
    srv = make_server("127.0.0.1", 0, Store(str(tmp_path / "n.db")), None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert post(f"http://127.0.0.1:{srv.server_address[1]}/api/mode", b'{"mode":"on"}') == 503
    finally:
        srv.shutdown()


def test_dashboard_served(server):
    base, *_ = server
    html = urllib.request.urlopen(base + "/", timeout=5).read().decode()
    assert "EventSource" in html
    assert "mqtt.connect" not in html and "mqtt.min.js" not in html     # no broker access from the browser
