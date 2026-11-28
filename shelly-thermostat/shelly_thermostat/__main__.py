"""python -m shelly_thermostat {collector|controller|api|all}

`all` supervises the three roles as separate OS processes (restart on crash, clean shutdown),
which is what the container runs. Each role can also be started on its own.
"""
from __future__ import annotations

import logging
import signal
import subprocess
import sys
import time

ROLES = ("collector", "controller", "api")


def run_role(role: str) -> None:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s %(levelname)s [{role}] %(message)s")
    if role == "collector":
        from .collector import main
    elif role == "controller":
        from .controller import main
    else:
        from .api import main
    main()


def validate() -> None:
    """Fail fast (before spawning anything) if the environment is incomplete."""
    from .api import ApiConfig
    from .collector import CollectorConfig
    from .controller import ControllerConfig
    CollectorConfig.from_env()
    ControllerConfig.from_env()
    ApiConfig.from_env()


def supervise() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [supervisor] %(message)s")
    log = logging.getLogger("supervisor")
    try:
        validate()
    except Exception as e:  # noqa: BLE001
        log.error("configuration error: %s", e)
        return 2
    stopping = False

    def _stop(*_a) -> None:
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _stop)
    procs: dict[str, subprocess.Popen] = {}
    started: dict[str, float] = {}
    backoff = {r: 1.0 for r in ROLES}
    next_start = {r: 0.0 for r in ROLES}
    while not stopping:
        now = time.time()
        for r in ROLES:
            p = procs.get(r)
            if p is not None and p.poll() is not None:
                ran = now - started[r]
                backoff[r] = 1.0 if ran > 30 else min(backoff[r] * 2, 30.0)
                next_start[r] = now + backoff[r]
                log.warning("%s exited with %s after %.0fs; restarting in %.0fs", r, p.returncode, ran, backoff[r])
                procs[r] = None
            if procs.get(r) is None and now >= next_start[r]:
                procs[r] = subprocess.Popen([sys.executable, "-m", "shelly_thermostat", r])
                started[r] = now
                log.info("started %s (pid %d)", r, procs[r].pid)
        time.sleep(1)
    for p in procs.values():
        if p and p.poll() is None:
            p.terminate()
    deadline = time.time() + 10
    for p in procs.values():
        if p:
            try:
                p.wait(max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else "all"
    if arg == "all":
        return supervise()
    if arg in ROLES:
        run_role(arg)
        return 0
    print(__doc__)
    return 64


if __name__ == "__main__":
    sys.exit(main())
