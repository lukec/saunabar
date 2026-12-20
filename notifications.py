"""Alert routing, configuration and local Messages handoff. No sauna controls."""

import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

import cloud
import sms

CHANNELS = ("off", "imessage", "twilio")
TEST = "SAUNA TEST · Alerts are working. No heater command was sent."
APP = Path.home() / "Applications/SaunaBar.app"
EMAIL = r"[a-zA-Z0-9_.+%-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}"


def channel(settings):
    # Older installs used the sms flag alone. Unknown channels must never send.
    value = settings.get("channel", "twilio" if settings.get("sms") is True else "off")
    return value if value in CHANNELS else "off"


def destination(settings, name):
    if name == "twilio":
        return settings.get("phone", "")
    if name == "imessage":
        return settings.get("imessage_to", "") or settings.get("phone", "")
    return ""


def validate(name, to):
    if not isinstance(to, str) or len(to) > 254:
        raise cloud.Problem("Invalid destination.")
    if re.fullmatch(sms.PHONE, to):
        return
    if name == "imessage" and re.fullmatch(EMAIL, to):
        return
    raise cloud.Problem("Use a phone number with + and country code, or an email for iMessage.")


def updated(settings, name, fields):
    if name not in CHANNELS:
        raise cloud.Problem("Unknown alert channel.")
    result = {**settings, "channel": name}
    result.pop("sms", None)
    if name == "off":
        return result
    to = fields.get("to", "").strip() or destination(settings, name)
    validate(name, to)
    if name == "imessage":
        result["imessage_to"] = to
    elif name == "twilio":
        keys = tuple(fields.get(k, "").strip() for k in ("sid", "token", "sender"))
        if any(keys):
            sms.validate_keys(keys)
            if to == keys[2]:
                raise cloud.Problem("Twilio sender and recipient must differ.")
            sms.configure(keys)
        else:
            try:
                keys = sms.load()
            except (cloud.Problem, ValueError, TypeError):
                raise cloud.Problem(
                    "Enter a Twilio Account SID, Auth Token and sender number."
                ) from None
            if to == keys[2]:
                raise cloud.Problem("Twilio sender and recipient must differ.")
        result["phone"] = to
    return result


def prompt(settings, name, from_env=False):
    if name == "off":
        return {}
    if from_env:
        if name != "twilio":
            raise cloud.Problem("Environment import is for Twilio only.")
        keys = [os.getenv(k, "") for k in sms.NAMES]
        if not all(keys) or not os.getenv("SAUNABAR_TO"):
            raise cloud.Problem("Set SAUNABAR_TO and all three Twilio variables before import.")
        return {
            "to": os.environ["SAUNABAR_TO"],
            "sid": keys[0],
            "token": keys[1],
            "sender": keys[2],
        }
    if not sys.stdin.isatty():
        raise cloud.Problem("Use the alert settings in SaunaBar or an interactive Terminal.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        fields = {"to": getpass.getpass("Destination (hidden, blank keeps saved destination): ")}
        if name == "twilio":
            fields["sid"] = getpass.getpass("Twilio Account SID (blank reuses Keychain): ")
            if fields["sid"]:
                fields["token"] = getpass.getpass("Twilio Auth Token: ")
                fields["sender"] = getpass.getpass("Twilio sender number with country code: ")
    return fields


def imessage(to, text):
    # Launch the installed app under its own Automation identity, even when the
    # menu is closed. No phone number, email or message appears in arguments.
    validate("imessage", to)
    try:
        with tempfile.TemporaryDirectory(dir=cloud.ROOT) as tmp:
            payload = Path(tmp) / "request"
            reply = Path(tmp) / "result"
            payload.write_text(json.dumps({"to": to, "text": text}))
            reply.touch(mode=0o600)
            subprocess.run(
                [
                    "/usr/bin/open",
                    "-n",
                    "-g",
                    "-W",
                    "--stdin",
                    str(payload),
                    "--stdout",
                    str(reply),
                    "--stderr",
                    "/dev/null",
                    str(APP),
                    "--args",
                    "--deliver-imessage",
                ],
                check=True,
                timeout=75,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            result = reply.read_text().strip()
    except (OSError, subprocess.SubprocessError):
        raise cloud.Problem(
            "Messages did not confirm submission. Check the Mac before retrying."
        ) from None
    if result == "submitted":
        return result
    if result == "denied":
        raise cloud.Problem(
            "Allow SaunaBar to control Messages in Privacy & Security → Automation."
        )
    raise cloud.Problem("Check your iMessage account and the destination in Messages.")


def send(settings, text):
    name = channel(settings)
    if name == "off":
        raise cloud.Problem("Choose an alert channel before sending a test.")
    if not (
        text == TEST
        or text.startswith(("SAUNA ON · ", "SAUNA OFF · ", "SAUNA HEATING · ", "SAUNA READY · "))
    ):
        raise cloud.Problem("Invalid alert.")
    to = destination(settings, name)
    validate(name, to)
    if name == "imessage":
        return imessage(to, text)
    return sms.send(to, text)
