#!/usr/bin/env python3
"""Install for the logged-in macOS user. No root, network downloads or passwords."""

import os
import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

BASE = Path(__file__).resolve().parent
HOME = Path.home()
ROOT = HOME / "Library/Application Support/SaunaBar"
APPS = HOME / "Applications"
AGENTS = HOME / "Library/LaunchAgents"
PYTHON = "/usr/bin/python3"
DOMAIN = "gui/" + str(os.getuid())
MENU = "local.saunabar.menu"
MONITOR = "local.saunabar.monitor"


def app(directory):
    name, identifier = "SaunaBar", MENU
    dest = directory / (name + ".app")
    if dest.exists():
        info = plistlib.loads((dest / "Contents/Info.plist").read_bytes())
        if info.get("CFBundleIdentifier") != identifier:
            raise SystemExit("A different app already has that name.")
    meta = {
        "CFBundleExecutable": name,
        "CFBundleIdentifier": identifier,
        "CFBundleName": name,
        "CFBundleDisplayName": name,
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "6",
        "CFBundleShortVersionString": "1.3.1",
        "NSAppleEventsUsageDescription": "Send sauna alerts to your selected recipient through Messages.",
        "NSLocalNetworkUsageDescription": "Let Apple Home discover and control the Sauna accessory on your local network.",
        "NSBonjourServices": ["_hap._tcp"],
        "SaunaBarPython": PYTHON,
        "LSUIElement": True,
        "LSMinimumSystemVersion": "14.0",
        "NSHighResolutionCapable": True,
    }
    with TemporaryDirectory(dir=directory) as temp:
        bundle = Path(temp) / (name + ".app")
        contents = bundle / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps(meta))
        target = platform.machine() + "-apple-macos14.0"
        subprocess.run(
            [
                "xcrun",
                "swiftc",
                "-target",
                target,
                "-swift-version",
                "5",
                "-O",
                str(BASE / "main.swift"),
                str(BASE / "AlertSettings.swift"),
                str(BASE / "MessageBridge.swift"),
                str(BASE / "AppleHome.swift"),
                "-o",
                str(contents / "MacOS" / name),
            ],
            check=True,
        )
        subprocess.run(["codesign", "--force", "-s", "-", str(bundle)], check=True)
        subprocess.run(["codesign", "--verify", str(bundle)], check=True)
        previous = Path(temp) / "previous.app"
        if dest.exists():
            dest.rename(previous)
        try:
            bundle.rename(dest)
        except OSError:
            if previous.exists():
                previous.rename(dest)
            raise
    return dest / "Contents/MacOS" / name


def service(label, args, **schedule):
    conf = dict(
        Label=label,
        ProgramArguments=list(map(str, args)),
        RunAtLoad=True,
        StandardOutPath="/dev/null",
        StandardErrorPath="/dev/null",
        Umask=0o077,
        **schedule,
    )
    path = AGENTS / (label + ".plist")
    if path.exists() and plistlib.loads(path.read_bytes()).get("Label") != label:
        raise SystemExit("LaunchAgent name conflict")
    subprocess.run(["launchctl", "bootout", DOMAIN + "/" + label], capture_output=True, check=False)
    path.write_bytes(plistlib.dumps(conf))
    # bootout returns while the old label can still be unloading. Retry only
    # the transient launchd EIO response, never a heater or messaging action.
    for delay in (0, 0.25, 0.5, 1, 2, 3):
        time.sleep(delay)
        result = subprocess.run(
            ["launchctl", "bootstrap", DOMAIN, str(path)], check=False, capture_output=True
        )
        if result.returncode == 0:
            return
        if result.returncode != 5:
            break
    raise SystemExit(
        f"Could not load {label} (launchctl {result.returncode}). Rerun Install.command after logging in."
    )


def main():
    os.umask(0o077)
    if sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0]) < 14:
        raise SystemExit("SaunaBar requires macOS 14 or newer.")
    if sys.argv[1:] == ["--check-build"]:
        with TemporaryDirectory() as directory:
            binary = app(Path(directory))
            subprocess.run([str(binary), "--check-bridge"], check=True)
            print("Signed app build and Messages script passed. No message sent.")
        return
    if sys.argv[1:] not in ([], ["--monitor"]):
        raise SystemExit("Usage: python3 install.py [--check-build | --monitor]")
    for directory in (APPS, AGENTS, HOME / "bin", ROOT):
        directory.mkdir(parents=True, exist_ok=True)
    ROOT.chmod(0o700)
    cli = HOME / "bin/sauna"
    wrapper = (
        "#!/bin/sh\n# Local SaunaBar CLI\nexec "
        + shlex.join([PYTHON, "-B", str(ROOT / "sauna.py")])
        + ' "$@"\n'
    )
    if cli.exists() and "Local SaunaBar CLI" not in cli.read_text():
        raise SystemExit("Another sauna executable already exists in ~/bin")
    files = (
        "weather.py",
        "sauna.py",
        "cloud.py",
        "monitor.py",
        "sms.py",
        "notifications.py",
        "README.md",
    )
    if not all((BASE / name).is_file() for name in files):
        raise SystemExit(
            "Missing SaunaBar source files. Extract the whole release before installing."
        )
    if sys.argv[1:] != ["--monitor"]:
        binary = app(APPS)
    for name in files:
        tmp = ROOT / ("." + name + ".new")
        shutil.copyfile(BASE / name, tmp)
        tmp.replace(ROOT / name)
    cli.write_text(wrapper)
    cli.chmod(0o700)
    service(MONITOR, [PYTHON, "-B", ROOT / "sauna.py", "service"], StartInterval=60)
    if sys.argv[1:] == ["--monitor"]:
        return
    service(MENU, [binary], KeepAlive={"SuccessfulExit": False}, ThrottleInterval=20)
    print("Installed SaunaBar, login agents, and ~/bin/sauna.")


if __name__ == "__main__":
    main()
