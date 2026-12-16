"""Run a single HomeKit write through the same owner and state checks as SaunaBar."""

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "HomeKit"


def authorize(issued, path=STATE):
    # Check again immediately before POST. Never run a delayed start on wake,
    # after a stop request, or after the owner revoked permission.
    status = json.loads((path / "health.json").read_text())
    if not (
        0 <= time.time() - issued <= 5
        and status.get("paired") is True
        and status.get("online") is True
        and 0 <= time.time() - status["checked"] < 15
        and (path / "allow-start").read_text() == "yes"
        and (path / "request").read_text() == str(round(issued * 1000))
    ):
        raise PermissionError("Home start unavailable")


def main():
    os.umask(0o077)
    sys.path.insert(0, str(ROOT))
    import monitor
    import sauna

    if ROOT != sauna.ROOT or len(sys.argv) != 3 or sys.argv[1] not in ("start", "stop"):
        return 2
    action, issued = sys.argv[1], int(sys.argv[2]) / 1000
    # Keep just the most recent timings per action. No raw requests or responses.
    times = {"received": issued}

    def mark(stage):
        times[stage] = time.time()
        try:
            sauna.write_json(STATE / f"last-{action}.json", times)
        except OSError:
            pass  # A diagnostic failure must never prevent a stop.

    mark("started")
    db = monitor.connect(sauna.DB)
    try:

        def accepted():
            mark("accepted")

        if action == "start":
            result = sauna.control(
                db,
                "start",
                85,
                60,
                before_start=lambda: authorize(issued),
                accepted=accepted,
                homekit=True,
            )
        else:
            result = sauna.control(db, "stop", accepted=accepted, homekit=True)
        if result.get("controller_confirmed"):
            mark("confirmed")
            return 0
        return 1
    finally:
        if "confirmed" not in times:
            mark("unconfirmed")
        db.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt):  # noqa: BLE001
        # Protect credentials and avoid logging provider responses.
        sys.exit(1)
