"""Check the installed accessory from macOS without reading any pairing material."""

import json
import os
import pty
import re
import select
import socket
import subprocess
import time
from pathlib import Path

ROOT = Path.home() / "Library/Application Support/SaunaBar/HomeKit"


def resolve(name="Sauna", service="_hap._tcp", timeout=5):
    # dns-sd buffers piped output until well after our deadline. Keep its raw
    # records local, including any accessory identifiers and network details.
    reader, writer = pty.openpty()
    try:
        with subprocess.Popen(
            ["/usr/bin/dns-sd", "-L", name, service, "local."],
            stdout=writer,
            stderr=subprocess.DEVNULL,
        ) as child:
            try:
                deadline = time.monotonic() + timeout
                output = b""
                while (remaining := deadline - time.monotonic()) > 0:
                    if not select.select([reader], [], [], remaining)[0]:
                        break
                    chunk = os.read(reader, 8192)
                    if not chunk:
                        break
                    output += chunk
                    if len(output) > 65536:
                        break
            finally:
                child.terminate()
    finally:
        os.close(reader)
        os.close(writer)
    return output.decode(errors="replace")


def visible(records):
    external = {str(i) for i, name in socket.if_nameindex() if name.startswith("en")}
    return any(n in external for n in re.findall(r"\(interface (\d+)\)", records))


def timing(action, root=ROOT):
    try:
        times = json.loads((root / f"last-{action}.json").read_text())
        when = float(times["received"])
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
        stages = [
            f"{key} +{times[key] - when:.1f}s"
            for key in ("accepted", "confirmed", "unconfirmed")
            if key in times
        ]
        return f"Last Home {action} at {stamp}, " + (
            ", ".join(stages) or "no result yet"
        )
    except (OSError, KeyError, ValueError, OverflowError, TypeError):
        return None


def main():
    try:
        health = json.loads((ROOT / "health.json").read_text())
        if not health["online"] or not 0 <= time.time() - health["checked"] < 15:
            raise ValueError("offline")
        print(
            "Accessory running.",
            "Paired." if health["paired"] else "Unpaired.",
            "Starts enabled." if health["starts"] else "Starts disabled.",
        )
        if health["ready"]:
            print(
                f"{health['temperature']}°C.",
                "Session active." if health["active"] else "No active session.",
            )
        else:
            print("Fresh reading unavailable.")
        for action in ("start", "stop"):
            if line := timing(action):
                print(line)
        if not visible(resolve()):
            raise SystemExit(
                "Sauna did not resolve on a LAN interface. Check Local Network permission and Bonjour."
            )
        print(
            "Bonjour resolved Sauna on this Mac's LAN. Verify pairing separately on the iPhone."
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise SystemExit(
            "Could not verify the accessory. Check the Apple Home login job and network."
        ) from None


if __name__ == "__main__":
    main()
