"""Install an optional per-user HAP accessory. All pairing data stays outside the checkout."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import install

ROOT = install.ROOT
LABEL = "local.saunabar.homekit"
DEST = ROOT / "AppleHome"
AGENT = install.AGENTS / (LABEL + ".plist")


def disable():
    (ROOT / "HomeKit/allow-start").unlink(missing_ok=True)
    (ROOT / "HomeKit/request").unlink(missing_ok=True)
    subprocess.run(
        ["launchctl", "bootout", install.DOMAIN + "/" + LABEL],
        capture_output=True,
        check=False,
    )
    if subprocess.run(
        ["launchctl", "print", install.DOMAIN + "/" + LABEL],
        capture_output=True,
        check=False,
    ).returncode == 0:
        raise SystemExit("The Apple Home job is still loaded. Check launchctl before retrying.")
    AGENT.unlink(missing_ok=True)
    print(
        "Apple Home job removed. Pairing history is preserved. Check the heater separately."
    )


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["--disable"]:
        disable()
        return
    if sys.argv[1:]:
        raise SystemExit("Use make homekit or make homekit-off.")
    if not (ROOT / "sauna.py").exists():
        raise SystemExit("Install SaunaBar first.")
    # Prefer stable Homebrew paths to an interactive shell's version manager.
    directories = ["/opt/homebrew/bin", "/usr/local/bin", *os.get_exec_path()]
    for directory in directories:
        node = Path(directory) / "node"
        npm = Path(directory) / "npm"
        if not (directory.startswith("/") and node.is_file() and npm.is_file()):
            continue
        version = subprocess.check_output(
            [str(node), "-p", "process.versions.node"], text=True
        )
        major, minor, *_ = map(int, version.strip().split("."))
        if major in (24, 26) or (major == 22 and minor >= 12):
            break
    else:
        raise SystemExit("Install Node.js 22.12+, 24 or 26 with npm.")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        stage = Path(tmp) / "AppleHome"
        stage.mkdir()
        for file in (
            "server.js",
            "accessory.js",
            "control.py",
            "test.js",
            "package.json",
            "package-lock.json",
        ):
            shutil.copyfile(BASE / file, stage / file)
        subprocess.run(
            [
                str(npm),
                "ci",
                "--omit=dev",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
            ],
            cwd=stage,
            env={**os.environ, "PATH": directory + ":" + os.environ["PATH"]},
            check=True,
        )
        subprocess.run([str(node), "--test", "test.js"], cwd=stage, check=True)
        backup = Path(tmp) / "old"
        if DEST.exists():
            DEST.rename(backup)
        try:
            stage.rename(DEST)
            install.service(
                LABEL,
                [
                    install.APPS / "SaunaBar.app/Contents/MacOS/SaunaBar",
                    "--apple-home-service",
                    str(node),
                ],
                AssociatedBundleIdentifiers=[install.MENU],
                KeepAlive=True,
                ThrottleInterval=20,
            )
        except (OSError, subprocess.SubprocessError, SystemExit):
            if DEST.exists():
                DEST.rename(stage)
            if backup.exists():
                backup.rename(DEST)
            raise
    print("Open SaunaBar → Settings → Apple Home on this Mac to pair.")


if __name__ == "__main__":
    main()
