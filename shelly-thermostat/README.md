# shelly-thermostat

Night-tariff heating: reads a Shelly H&T Gen3 over MQTT, switches a Shelly Plug S Gen3 with
hysteresis, stores the history (temperature, humidity, plug state, power/current/energy) and
serves a live dashboard. Architecture and protocol details: [CLAUDE.md](CLAUDE.md).

## Run it on a Mac (Apple `container`)

Needs Apple silicon, macOS 26 and the [`container`](https://github.com/apple/container) CLI.

```bash
git clone git@github.com:insidin/datafetcher.git && cd datafetcher/shelly-thermostat
cp .env.example .env        # fill in broker host + reader/writer logins (git-ignored)
bash scripts/build.sh
bash scripts/install.sh --dry-run    # first start: logs commands, never switches the plug
bash scripts/install.sh              # real run
```

Open <http://127.0.0.1:8080/>. To update later: `git pull && bash scripts/install.sh --build`.
History survives updates (named volume `thermostat-data`).

| Setting | Where |
|---|---|
| Broker, logins, device prefixes, thresholds, tariff hours | `.env` (see `.env.example`) |
| Port / LAN exposure | `PORT=8080 BIND=127.0.0.1` (use `BIND=0.0.0.0` for the LAN — the API has no login) |
| Remote access | Tailscale: `tailscale serve --bg 8080` |

Run only **one** instance against a given plug, and keep the three processes in one container.
The container does not restart after a reboot: re-run `scripts/install.sh`.

## Develop

```bash
pip install -r requirements.txt pytest && python -m pytest tests
```
