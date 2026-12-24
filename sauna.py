#!/usr/bin/env python3
"""SaunaBar CLI and local monitor. No network listener or AI services."""

import argparse
import getpass
import json
import os
import sqlite3
import sys
import time
import warnings

import cloud
import monitor
import notifications
import weather

ROOT = cloud.ROOT
DB = ROOT / "sauna.sqlite3"
SETTINGS = ROOT / "settings.json"
SNAPSHOT = ROOT / "status.json"


def heater_power(value):
    try:
        kw = float(value)
    except (TypeError, ValueError, OverflowError):
        kw = 0
    if isinstance(value, bool) or not 0 < kw <= 100:
        raise cloud.Problem("Enter heater power in kW, greater than 0 and at most 100.")
    return kw


def config():
    settings = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    if not 0 < settings.get("rate", monitor.RATE) < 2:
        raise cloud.Problem("Invalid electricity rate.")
    return settings


def sampling_settings():
    settings = config()
    return {
        "rate": settings.get("rate", monitor.RATE),
        "heater_kw": heater_power(settings.get("heater_kw", monitor.HEATER_KW)),
        "time_of_day": settings.get("time_of_day", False),
        "alerts_enabled": notifications.channel(settings) != "off",
    }


def write_json(path, value):
    tmp = path.with_name("." + path.name + "." + str(os.getpid()))
    tmp.write_text(json.dumps(value, allow_nan=False, ensure_ascii=False))
    tmp.chmod(0o600)
    tmp.replace(path)


def publish(db, state, problem=None):
    s = dict(state or {})
    s["problem"] = problem
    s["api"] = s.get("source") == "API" and not problem
    s["updated"] = int(time.time())
    request_at = monitor.get(db, "last_start_request", 0)
    s["pending_start"] = bool(request_at and s.get("reported", 0) <= request_at)
    s["history"] = monitor.visit_history(db, 5, completed_only=True)
    s["trend"] = [
        dict(r)
        for r in db.execute(
            "SELECT reported,temp_c FROM samples WHERE observed>=? ORDER BY observed DESC LIMIT 120",
            (s["updated"] - 24 * 3600,),
        )
    ][::-1]
    # Include the current live point without changing the idle database cadence.
    if s.get("valid") and (not s["trend"] or s["reported"] > s["trend"][-1]["reported"]):
        s["trend"].append({"reported": s["reported"], "temp_c": s["temp"]})
    s["pending"] = db.execute("SELECT count(*) FROM outbox WHERE status='pending'").fetchone()[0]
    s["alert_error"] = monitor.get(db, "alert_error")
    settings = config()
    s["channel"] = notifications.channel(settings)
    s["sms"] = s["channel"] == "twilio"
    s["has_phone"] = bool(settings.get("phone"))
    s["has_imessage"] = bool(settings.get("imessage_to") or s["has_phone"])
    s["receipt"] = monitor.get(db, "receipt")
    s["time_of_day"] = bool(settings.get("time_of_day"))
    s["rate"] = settings.get("rate", monitor.RATE)
    s["heater_kw"] = heater_power(settings.get("heater_kw", monitor.HEATER_KW))
    s["duty"] = monitor.DUTY
    write_json(SNAPSHOT, s)
    return s


def tick(db):
    try:
        _, raw = cloud.state()
        with db:
            s = monitor.observe(db, raw, int(time.time()), "API", sampling_settings())
            monitor.put(db, "last_check", int(time.time()))
        return publish(db, s)
    except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error, cloud.Problem) as exc:
        s = monitor.get(db, "state", {})
        s.update(valid=False, eta=None)
        reason = "No current report. Check the connection."
        if isinstance(exc, cloud.Expired) or (
            isinstance(exc, cloud.Problem) and "Keychain" in str(exc)
        ):
            reason = "Sign in for direct API access."
        return publish(db, s, reason)


def confirmation_delays(action, homekit):
    """Bound background checks even when the device never publishes a new report."""
    early = (0.5, 0.8, 1, 1.4, 1.6) if action == "stop" else ()
    if not homekit:
        # Keep foreground CLI and menu calls responsive.
        yield from (early + (3, 4, 5, 5, 5) if early else (2, 3, 5, 5, 5, 5, 5))
        return
    deadline = time.monotonic() + 90
    for delay in early + (2,) * 45:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        yield min(remaining, delay)


def control(
    db, action, target=None, minutes=None, *, before_start=None, accepted=None, homekit=False
):
    # The monitor and alerts do not call this. Apple Home rechecks start permission.
    with cloud.locked("control"):
        last = monitor.get(db, "last_control", {})
        if action == "start":
            if (
                last.get("action") == "stop"
                and not last.get("confirmed")
                and time.time() - last["requested"] < last.get("guard_seconds", 60)
            ):
                raise cloud.Problem("A stop is still unconfirmed. Check the controller.")
            if before_start is not None:
                before_start()
            pair, raw = cloud.state()
            s = monitor.normalize(raw, int(time.time()))
            if not s["valid"] or s["phase"] != "idle" or s["fault"] or s["target"] != 0:
                raise cloud.Problem(
                    "Start refused. A recent idle report with no fault is required."
                )
            if int(time.time()) - s["reported"] > 360:
                raise cloud.Problem("Start refused. Wait for the next controller report.")
            previous = monitor.get(db, "last_start_request", 0)
            if time.time() - previous < 90 or s["reported"] <= previous:
                raise cloud.Problem("A start was already requested. Check the controller.")
            with db:
                monitor.put(db, "last_start_request", int(time.time()))
            with cloud.locked("tick"):
                publish(db, dict(s, source="API"))
        elif action == "stop":
            # A stop remains available even if the temperature report is stale.
            pair = cloud.session()
        else:
            raise cloud.Problem("Unsupported command.")
        requested = time.time()
        attempt = {
            "id": last.get("id", 0) + 1,
            "action": action,
            "requested": requested,
            "guard_seconds": 90 if homekit else 60,
        }
        baseline = monitor.get(db, "state", {}).get("reported", 0)
        with db:
            monitor.put(db, "last_control", attempt)
        try:
            if action == "start" and before_start is not None:
                cloud.command(pair, action, target, minutes, before_start=before_start)
            else:
                cloud.command(pair, action, target, minutes)
        except cloud.Problem:
            raise cloud.Problem(
                "Control not confirmed. Check Nootka before trying again."
            ) from None

    # Serialize dispatch only. An Off must not wait for the previous On's polling.
    if accepted:
        accepted()

    def check_current():
        if monitor.get(db, "last_control", {}).get("id") != attempt["id"]:
            raise cloud.Problem("Superseded by a newer command. Check the controller.")

    # Check quickly during Home's response window. Only repeat reads, never writes.
    failures = 0
    for wait in confirmation_delays(action, homekit):
        time.sleep(wait)
        check_current()
        try:
            _, raw = cloud.state()
            now = int(time.time())
            s = monitor.normalize(raw, now)
        except (ValueError, TypeError, cloud.Problem) as exc:
            failures += 1
            if failures >= 3 or "HTTP 429" in str(exc):
                break
            continue
        failures = 0
        if s["reported"] < int(requested) or not s["valid"]:
            continue
        if action == "stop":
            if (
                s["phase"] != "idle"
                or s["target"] != 0
                or s["reported"] <= baseline
                or s["reported"] <= monitor.get(db, "last_start_request", 0)
            ):
                continue
        elif not (
            s["phase"] == "active"
            and s["target"] == target
            and s["duration"] == minutes * 60
            and s["start"] >= int(requested) - 30
        ):
            continue
        with cloud.locked("tick"):
            # Another command may have arrived while the API read was in flight.
            with db:
                db.execute("BEGIN IMMEDIATE")
                check_current()
                if s["reported"] < monitor.get(db, "state", {}).get("reported", 0):
                    continue
                s = monitor.observe(db, raw, now, "API", sampling_settings())
                monitor.put(db, "last_control", dict(attempt, confirmed=True))
            publish(db, s)
        return {
            "action": action,
            "controller_confirmed": True,
            "phase": s["phase"],
            "temp_c": s["temp"],
        }
    raise cloud.Problem(
        "Request accepted, awaiting controller confirmation. Check Nootka before retrying."
    )


def alerts(db, action, identifier=None, reason=None, error=None):
    now = int(time.time())
    with cloud.locked("outbox"), db:
        if action == "next":
            db.execute(
                """UPDATE outbox SET status='expired' WHERE status='pending'
                AND ((kind='stop' AND due<?) OR (kind!='stop' AND due<?))""",
                (now - 3600, now - 180),
            )
            db.execute(
                "UPDATE outbox SET status='uncertain' WHERE status='sending' AND due<?",
                (now - 180,),
            )
            row = db.execute(
                "SELECT id,message FROM outbox WHERE status='pending' AND due<=? ORDER BY id LIMIT 1",
                (now,),
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE outbox SET status='sending',attempts=attempts+1 WHERE id=?",
                    (row["id"],),
                )
                return dict(row)
            return {}
        if action not in ("sent", "failed") or type(identifier) is not int:
            raise cloud.Problem("Unknown delivery result.")
        new_status = {"sent": "sent", "failed": "uncertain"}[action]
        db.execute(
            "UPDATE outbox SET status=? WHERE id=? AND status='sending'", (new_status, identifier)
        )
        monitor.put(db, "receipt", reason)
        monitor.put(
            db,
            "alert_error",
            None if action == "sent" else (error or "Check alert delivery. No automatic retries."),
        )
        return {"result": new_status}


def deliver(db):
    # Hold only the notification lock during delivery. Controls remain independent.
    with cloud.locked("delivery"):
        settings = config()
        if notifications.channel(settings) == "off":
            return
        for _ in range(3):
            item = alerts(db, "next")
            if not item:
                return
            error = None
            try:
                receipt = notifications.send(settings, item["message"])
            except cloud.Problem as exc:
                receipt = "unconfirmed"
                error = str(exc)
            except Exception:  # noqa: BLE001 - never replay an ambiguous send
                receipt = "unconfirmed"
            result = (
                "failed"
                if receipt in ("failed", "undelivered", "canceled", "unconfirmed")
                else "sent"
            )
            alerts(db, result, item["id"], receipt, error)


def set_channel(db, name, fields):
    with cloud.locked("delivery"), cloud.locked("tick"):
        settings = notifications.updated(config(), name, fields)
        # Alerts queued for one recipient must not follow a channel switch.
        with db:
            db.execute("UPDATE outbox SET status='muted' WHERE status='pending'")
            monitor.put(db, "receipt", None)
            monitor.put(db, "alert_error", None)
        write_json(SETTINGS, settings)
    return (
        "Alerts off."
        if name == "off"
        else ("Twilio SMS saved." if name == "twilio" else "iMessage saved.")
    )


def configure(db, args):
    name = args.channel
    if name == "show":
        return "Alert channel is " + notifications.channel(config()) + "."
    if name == "test":
        with cloud.locked("delivery"):
            result = notifications.send(config(), notifications.TEST)
        if result in ("failed", "undelivered", "canceled"):
            raise cloud.Problem("The test message failed. Check your alert settings.")
        if result == "submitted":
            return "Test submitted to Messages. Check the receiving device."
        return "Twilio test status is " + result + "."
    if args.form:
        if sys.stdin.isatty():
            raise cloud.Problem("Use the SaunaBar alert form.")
        fields = json.loads(sys.stdin.buffer.read(4096))
    else:
        fields = notifications.prompt(config(), name, args.from_env)
    return set_channel(db, name, fields)


def power_setting(db, value=None):
    # Estimates are local. No controller request, alert or session change.
    with cloud.locked("tick"):
        settings = config()
        if value is not None:
            if value == "default":
                settings.pop("heater_kw", None)
            else:
                settings["heater_kw"] = heater_power(value)
            write_json(SETTINGS, settings)
            if SNAPSHOT.exists():
                previous = json.loads(SNAPSHOT.read_text())
                publish(db, previous, previous.get("problem"))
        kw = heater_power(settings.get("heater_kw", monitor.HEATER_KW))
        return f"{kw:g} kW at {monitor.DUTY:.0%} duty, ~{kw * monitor.DUTY:g} kWh per hour."


def weather_setting(db, args):
    now = int(time.time())
    if args:
        if args == ["off"]:
            location = None
        else:
            try:
                location = weather.grid(*args)
            except (TypeError, ValueError):
                raise cloud.Problem(
                    "Use sauna weather LATITUDE LONGITUDE or sauna weather off."
                ) from None
        with db:
            monitor.put(db, "weather_grid", location)
            monitor.put(db, "weather_attempt", 0)
        weather.refresh(db, now)
    if not monitor.get(db, "weather_grid"):
        return "Outdoor estimates off."
    temp = monitor.outdoor_c(db, now)
    estimate = f"{temp:g}°C" if temp is not None else "unavailable, using cabin readings"
    return f"Outdoor estimate {estimate}. Weather data by Open-Meteo (https://open-meteo.com/)."


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    p = argparse.ArgumentParser(description="Local Nootka monitor and explicit heater controls.")
    sub = p.add_subparsers(dest="action", required=True)
    for name in (
        "status",
        "tick",
        "service",
        "stop",
        "login",
        "snapshot",
        "sms-on",
        "sms-off",
        "peak-on",
        "peak-off",
    ):
        sub.add_parser(name)
    history = sub.add_parser("history", help="Recent sauna visits, including a current visit.")
    history.add_argument("--runs", action="store_true", help="Show individual controller runs.")
    power = sub.add_parser("power", help="Show or set estimated heater power for future sessions.")
    power.add_argument("kw", nargs="?", metavar="KW|default")
    outdoor = sub.add_parser(
        "weather", help="Show outdoor estimate, set a city location, or turn it off."
    )
    outdoor.add_argument("location", nargs="*", metavar="LATITUDE LONGITUDE|off")
    alert = sub.add_parser(
        "alerts", help="Choose the channel or send one test with saved settings."
    )
    alert.add_argument(
        "channel", nargs="?", choices=["show", "test", *notifications.CHANNELS], default="show"
    )
    source = alert.add_mutually_exclusive_group()
    source.add_argument(
        "--from-env", action="store_true", help="Import Twilio settings from the environment once."
    )
    source.add_argument("--form", action="store_true", help=argparse.SUPPRESS)
    start = sub.add_parser(
        "start", help="Start now, °C and minutes. Defaults to 85 °C for 60 minutes."
    )
    start.add_argument(
        "temperature", type=int, nargs="?", default=85, choices=range(30, 91), metavar="C"
    )
    start.add_argument(
        "minutes", type=int, nargs="?", default=60, choices=range(15, 61), metavar="MIN"
    )
    args = p.parse_args()
    if args.action == "login":
        if not sys.stdin.isatty():
            raise cloud.Problem("Run sauna login in Terminal.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            email = getpass.getpass("Nootka email (hidden): ").strip()
            password = getpass.getpass("Nootka password (hidden): ")
        if not email or not password:
            raise cloud.Problem("Both fields are required.")
        cloud.sign_in(password, email)
    db = monitor.connect(DB)
    try:
        if args.action == "weather":
            print(weather_setting(db, args.location))
            return 0
        if args.action == "power":
            print(power_setting(db, args.kw))
            return 0
        if args.action in ("alerts", "sms-off", "sms-on"):
            if args.action == "alerts":
                result = configure(db, args)
            else:
                result = set_channel(db, "twilio" if args.action == "sms-on" else "off", {})
            if args.action != "alerts" or args.channel not in ("show", "test"):
                with cloud.locked("tick"):
                    previous = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else {}
                    publish(db, previous, previous.get("problem"))
            print(result)
            return 0
        if args.action in ("start", "stop"):
            result = control(
                db, args.action, getattr(args, "temperature", None), getattr(args, "minutes", None)
            )
        elif args.action == "history":
            if args.runs:
                result = [
                    dict(r)
                    for r in db.execute("SELECT * FROM sessions ORDER BY start DESC LIMIT 30")
                ]
            else:
                result = monitor.visit_history(db, 30)
        else:
            with cloud.locked("tick"):
                if args.action == "snapshot":
                    result = json.loads(SNAPSHOT.read_text())
                    if time.time() - result.get("checked", 0) > 125:
                        result.update(valid=False, eta=None)
                else:
                    if args.action in ("peak-on", "peak-off"):
                        settings = config()
                        settings["time_of_day"] = args.action == "peak-on"
                        write_json(SETTINGS, settings)
                    result = tick(db)
            if args.action in ("tick", "service") and result.get("pending"):
                deliver(db)
                with cloud.locked("tick"):
                    if result.get("valid"):
                        publish(db, monitor.get(db, "state", {}))
            if args.action == "service":
                weather.refresh(db, int(time.time()))
            if args.action in ("tick", "service"):
                return 0
            result = {k: v for k, v in result.items() if k not in ("trend", "history")}
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
        if args.action in ("status", "snapshot") and not result.get("valid"):
            return 2
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except cloud.Problem as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - suppress private diagnostics
        sys.exit(
            "SaunaBar could not complete that operation. Check the app before retrying a control."
        )
