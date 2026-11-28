# CLAUDE.md — shelly-thermostat

Night-tariff heating with a Shelly H&T Gen3 (temperature) and a Shelly Plug S Gen3 (switch),
plus history and a live dashboard. All device I/O is MQTT. Three cooperating processes:

```
Shelly H&T / plug ──MQTT──► collector ──► SQLite (WAL) ◄── api ◄──HTTP+SSE── dashboard (browser)
                      │                                    │
                      └─────────► controller ◄──MQTT── POST /api/mode (retained shelly-thermostat/mode)
                                  │
                                  └─► <plug>/command/switch:0  and retained shelly-thermostat/status
```

| Process | Module | Does | Does not |
|---|---|---|---|
| collector | `collector.py` | MQTT → `samples`/`state` rows (throttled), heartbeat | decide anything, serve HTTP |
| controller | `controller.py` | policy → plug command, retained status | write the DB, serve HTTP |
| api | `api.py` | dashboard, `/api/history`, `/api/stream` (SSE), `POST /api/mode` | subscribe to device topics |

Shared: `config.py` (env), `parsing.py`, `policy.py` (pure), `store.py`, `mqttutil.py`.
Entry: `python -m shelly_thermostat {collector|controller|api|all}`; `all` supervises the three
(restart with backoff, fail-fast on bad config, clean SIGTERM) and is the container CMD.

## Data model
`samples(ts, kind, value)` append-only; kinds `temp` °C, `hum` %, `bat` %, `plug` 0/1,
`power` W, `voltage` V, `current` A, `energy` Wh (cumulative `aenergy.total`).
Its implicit **rowid is the stream cursor**. `state(key, value, ts)`: `status` (controller JSON),
`mode`, `sensor_online`, `plug_online`, `hb:collector`.

## Dashboard protocol (history first, then stream)
1. `GET /api/history?hours=N` → `{cursor, now, series, latest, state}`; `cursor` = max sample rowid included.
2. `GET /api/stream?after=<cursor>` → SSE `sample` (`id:` = rowid) and `state` events. Browsers
   reconnect by themselves with `Last-Event-ID`, which takes precedence over `?after=` → no gaps/repeats.
3. Controls: `POST /api/mode {"mode":"auto|on|off"}` publishes the retained mode over MQTT; the
   controller acts and reports back in `status.last_command`, which arrives on the stream.

## Behaviour to keep
- Heating only in the night window (default 22:00–06:00 + weekends); `DAY_ACTION=off|ignore` outside it.
- No/stale temperature (> `STALE_SEC`) at night → plug OFF (fail-safe).
- Manual `on`/`off` bypass the anti-flap throttle and are re-sent; `auto` stays throttled.
- Credentials only in the server env (`.env.example`); the browser never sees them.
- The HTTP API is unauthenticated: bind `127.0.0.1` (default) or put Tailscale in front.
- Several processes share one SQLite file: keep them in one container/host (WAL needs shared memory).

## Run / test
```bash
pip install -r requirements.txt pytest && python -m pytest tests
set -a; . ./.env; set +a; DRY_RUN=true python -m shelly_thermostat all     # or one role at a time
```
