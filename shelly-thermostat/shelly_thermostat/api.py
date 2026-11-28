"""API process: dashboard + history + live stream (Server-Sent Events). Reads the database only.

  GET  /                      dashboard
  GET  /api/history?hours=N   {cursor, now, series, latest, state}  -- load this first ...
  GET  /api/stream?after=C    SSE: `sample` and `state` events      -- ... then tap in from its cursor
  GET  /api/periods?hours=N   plug on/off periods + energy
  POST /api/mode {"mode":..}  publish retained <control>/mode over MQTT (the controller acts on it)

The stream is gapless: /api/history returns a cursor (a sample rowid); /api/stream resumes after
it, and browsers reconnect automatically with the standard Last-Event-ID header.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .config import MODES, Broker, Topics, broker_from_env, db_path, topics_from_env
from .mqttutil import Publisher, make_client, start
from .store import Store

log = logging.getLogger("api")
PAGE = Path(__file__).with_name("dashboard.html")
PING_EVERY = 15.0

PublishMode = Callable[[str], tuple[bool, str]]


def _hours(query: str) -> float:
    try:
        return max(0.01, min(float(parse_qs(query).get("hours", ["24"])[0]), 24 * 365))
    except ValueError:
        return 24.0


def _state_json(state: dict[str, dict]) -> dict:
    """state values are strings in the DB; hand structured ones (status) to the browser as JSON."""
    out = {}
    for k, row in state.items():
        try:
            val = json.loads(row["value"])
        except (TypeError, ValueError):
            val = row["value"]
        out[k] = {"value": val, "ts": row["ts"]}
    return out


def sse(event: str, data: object, event_id: int | None = None) -> bytes:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def make_server(host: str, port: int, store: Store, publish_mode: PublishMode | None = None,
                poll_interval: float = 1.0) -> ThreadingHTTPServer:

    class H(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: object, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802
            u = urlparse(self.path)
            if u.path in ("/", "/index.html") and PAGE.exists():
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/history":
                cursor, series = store.history(_hours(u.query))
                self._json({"cursor": cursor, "now": time.time(), "series": series,
                            "latest": store.last_values(), "state": _state_json(store.state_all())})
            elif u.path == "/api/periods":
                self._json(store.periods(_hours(u.query)))
            elif u.path == "/api/stream":
                self._stream(u)
            else:
                self._send(404, b"not found", "text/plain")

        def _stream(self, u) -> None:
            q = parse_qs(u.query)
            try:   # the browser's automatic reconnect sends Last-Event-ID; it wins over ?after=
                cursor = int(self.headers.get("Last-Event-ID") or q.get("after", [store.cursor()])[0])
            except ValueError:
                cursor = store.cursor()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            seen: dict[str, float] = {}
            last_write = time.time()
            try:
                while True:
                    out = b""
                    for rowid, ts, kind, value in store.since(cursor):
                        out += sse("sample", {"id": rowid, "ts": ts, "kind": kind, "v": value}, rowid)
                        cursor = rowid
                    for key, row in _state_json(store.state_all()).items():
                        if seen.get(key) != row["ts"]:
                            seen[key] = row["ts"]
                            out += sse("state", {"key": key, **row})
                    if not out and time.time() - last_write >= PING_EVERY:
                        out = b": ping\n\n"
                    if out:
                        self.wfile.write(out)
                        self.wfile.flush()
                        last_write = time.time()
                    time.sleep(poll_interval)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return                                   # client went away

        def do_POST(self) -> None:  # noqa: N802
            # Same-origin JSON only: blocks cross-site form posts against this unauthenticated API.
            origin = self.headers.get("Origin")
            if (urlparse(self.path).path != "/api/mode"
                    or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
                    or (origin and urlparse(origin).netloc != self.headers.get("Host"))):
                return self._send(403, b"forbidden", "text/plain")
            if publish_mode is None:
                return self._send(503, b"control disabled: no MQTT writer configured", "text/plain")
            try:
                mode = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)))).get("mode")
            except (ValueError, AttributeError):
                return self._send(400, b"bad request", "text/plain")
            if mode not in MODES:
                return self._send(400, b"mode must be auto|on|off", "text/plain")
            ok, detail = publish_mode(mode)
            log.info("mode %s requested: %s", mode, detail)
            self._json({"mode": mode, "published": ok, "detail": detail})

        def log_message(self, *_a) -> None:
            pass

    return ThreadingHTTPServer((host, port), H)


@dataclass(frozen=True)
class ApiConfig:
    db_path: str
    http_host: str
    http_port: int
    broker: Broker | None        # None: dashboard is read-only
    topics: Topics | None

    @classmethod
    def from_env(cls) -> "ApiConfig":
        e = os.environ.get
        try:
            broker, topics = broker_from_env(), topics_from_env()
        except RuntimeError as err:
            log.warning("control disabled (%s)", err)
            broker = topics = None
        return cls(db_path(), e("HTTP_HOST", "127.0.0.1"), int(e("HTTP_PORT", 8080)), broker, topics)


def main() -> None:
    cfg = ApiConfig.from_env()
    store = Store(cfg.db_path)
    publish_mode: PublishMode | None = None
    client = None
    if cfg.broker and cfg.topics:
        client = make_client("api", cfg.broker.wuser, cfg.broker.wpassword)
        pub = Publisher(client)
        start(client, cfg.broker)
        publish_mode = lambda m: pub.publish(cfg.topics.mode, m, retain=True, wait=True)  # noqa: E731
    httpd = make_server(cfg.http_host, cfg.http_port, store, publish_mode)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("dashboard on http://%s:%d/", cfg.http_host, cfg.http_port)
    stop.wait()
    httpd.shutdown()
    if client:
        client.loop_stop()
        client.disconnect()
