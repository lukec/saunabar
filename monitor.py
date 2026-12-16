"""Pure local sauna sampling, forecasting and alert decisions. Times are Unix seconds."""

import json
import math
import sqlite3
from datetime import datetime
from statistics import median

RATE = 0.1408
HEATER_KW = 9.0
DUTY = 0.8
HOT = 80
SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  observed INTEGER PRIMARY KEY, reported INTEGER NOT NULL, temp_c REAL NOT NULL,
  session TEXT NOT NULL, start INTEGER, target REAL, duration INTEGER, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_session ON samples(start,reported);
CREATE TABLE IF NOT EXISTS sessions (
  start INTEGER PRIMARY KEY, last_on INTEGER NOT NULL, planned_end INTEGER NOT NULL,
  ended INTEGER, initial_c REAL, peak_c REAL, hot_at INTEGER, kwh REAL, cost_cad REAL,
  rate REAL, time_of_day INTEGER, notified INTEGER DEFAULT 0, next_update INTEGER,
  ended_reason TEXT, heater_kw REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, session_start INTEGER, kind TEXT, due INTEGER,
  message TEXT, status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0,
  UNIQUE(session_start,kind,due));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path):
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    if not any(r["name"] == "heater_kw" for r in db.execute("PRAGMA table_info(sessions)")):
        # Existing sessions were priced with the original fixed 2.5 kW assumption.
        # Serialize the migration if the CLI and the monitor start together.
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not any(r["name"] == "heater_kw" for r in db.execute("PRAGMA table_info(sessions)")):
                db.execute("ALTER TABLE sessions ADD COLUMN heater_kw REAL NOT NULL DEFAULT 2.5")
    return db


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value, allow_nan=False)))


def get(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def normalize(raw, now):
    if not isinstance(raw, dict):
        raise TypeError("No state")

    def number(key):
        v = raw.get(key)
        if (
            isinstance(v, bool)
            or not isinstance(v, (int, float, str))
            or not math.isfinite(float(v))
        ):
            raise ValueError("Invalid state")
        return float(v)

    t = number("current_temperature_c")
    stamp = int(number("current_epoch_seconds"))
    start = int(number("start_epoch_seconds"))
    duration = int(number("session_duration_seconds"))
    target = number("target_temperature_c")
    if not -60 <= t <= 150 or stamp <= 0 or start < 0 or duration < 0 or not 0 <= target <= 150:
        raise ValueError("Bad state")
    if duration == 0:
        phase = "idle"
    elif not start or target <= 0:
        phase = "unknown"
    elif start > stamp:
        phase = "scheduled"
    elif start + duration <= stamp:
        phase = "ended"
    else:
        phase = "active"
    age = now - stamp
    # Idle hardware can report about once in five minutes. Only use a recent
    # active sample for a start/update, and never infer a stop from silence.
    valid = -30 <= age < (600 if phase == "idle" else 121) and phase != "unknown"
    fault = str(raw.get("sauna_error") or "").lower().strip() not in (
        "",
        "0",
        "none",
        "false",
        "ok",
    )
    return {
        "temp": t,
        "reported": stamp,
        "start": start,
        "duration": duration,
        "target": target,
        "phase": phase,
        "valid": valid,
        "fault": fault,
        "checked": now,
    }


def cost(start, end, rate=RATE, tod=False, heater_kw=HEATER_KW):
    """BC Hydro residential energy, before tax, fixed fees and rate riders."""
    average_kw = heater_kw * DUTY
    kwh = max(0, end - start) * average_kw / 3600
    amount = kwh * rate
    if tod:
        p = start
        while p < end:
            hour = datetime.fromtimestamp(p).hour
            q = min(end, (p // 60 + 1) * 60)
            adj = 0.05 if 16 <= hour < 21 else (-0.05 if hour >= 23 or hour < 7 else 0)
            amount += (q - p) * average_kw / 3600 * adj
            p = q
    return round(kwh, 5), round(amount, 6)


def clock(stamp):
    return datetime.fromtimestamp(stamp).strftime("%I:%M %p").lstrip("0")


def estimate(db, state):
    """Combine the median pairwise slope with similar completed warm-ups."""
    if state["phase"] != "active" or not state["valid"]:
        return None
    temp, stamp, start = state["temp"], state["reported"], state["start"]
    if temp > HOT:
        return {"at": stamp, "text": "Above 80°C now", "basis": "measured"}
    if state["target"] <= HOT:
        return {"at": None, "text": "Target is at or below 80°C", "basis": "target"}
    points = list(
        db.execute(
            """SELECT reported,avg(temp_c) FROM samples
        WHERE start=? AND session='active' AND reported>=? AND reported<=?
        GROUP BY reported ORDER BY reported""",
            (start, stamp - 900, stamp),
        )
    )
    if not points or points[-1][0] != stamp:
        points.append((stamp, temp))
    slopes = [
        (b[1] - a[1]) * 60 / (b[0] - a[0])
        for i, a in enumerate(points)
        for b in points[i + 1 :]
        if b[0] - a[0] >= 90
    ]
    history = [
        r[0]
        for r in db.execute(
            """SELECT s.hot_at-max(p.reported)
         FROM sessions s JOIN samples p ON s.start=p.start
         WHERE s.hot_at IS NOT NULL AND s.start!=? AND p.reported<s.hot_at
         AND p.session='active' AND abs(p.temp_c-?)<=2 AND p.target>80
         GROUP BY s.start ORDER BY s.start DESC LIMIT 15""",
            (start, temp),
        )
    ]
    slope = median(slopes) if slopes else None
    if slope is not None and slope <= 0.05 and len(points) >= 5:
        return {"at": None, "text": "Temperature has levelled off. ETA uncertain", "basis": "flat"}
    trend = max(1, 81 - temp) * 60 / slope if slope and slope > 0.05 else None
    if history:
        remaining = median(history)
        if trend:
            weight = min(0.65, len(slopes) / 30)
            remaining = remaining * (1 - weight) + trend * weight
        basis = "history + trend" if trend else "history"
    elif trend:
        remaining = trend
        basis = "recent trend"
    else:
        return {"at": None, "text": "Learning the heating rate", "basis": "waiting"}
    eta = stamp + math.ceil(remaining / 60) * 60
    if eta >= start + state["duration"]:
        text = "Above 80°C unlikely before the timer ends"
        if eta - stamp <= 7200:
            text = "Above 80°C around " + clock(eta) + " if heating continues past the timer"
        return {"at": eta, "text": text, "basis": basis}
    return {"at": eta, "text": "Above 80°C around " + clock(eta), "basis": basis}


def queue(db, start, kind, when, text):
    db.execute(
        "INSERT OR IGNORE INTO outbox(session_start,kind,due,message) VALUES(?,?,?,?)",
        (start, kind, when, text),
    )


def close_session(db, row, end, now, reason, enabled):
    start = row["start"]
    end = max(row["last_on"], min(end, row["planned_end"]))
    seconds = end - start
    kwh, amount = cost(start, end, row["rate"], bool(row["time_of_day"]), row["heater_kw"])
    db.execute(
        "UPDATE sessions SET ended=?,kwh=?,cost_cad=?,ended_reason=? WHERE start=?",
        (end, kwh, amount, reason, start),
    )
    db.execute(
        "UPDATE outbox SET status='superseded' WHERE session_start=? AND status='pending' AND kind!='stop'",
        (start,),
    )
    # An idle timestamp can be later than the real stop. Do not infer a >2 min
    # session solely from that later idle report.
    if enabled and row["last_on"] - start > 120:
        minutes, secs = divmod(seconds, 60)
        price = f"{amount * 100:.1f} cents" if amount < 0.1 else f"CA${amount:.2f}"
        text = f"SAUNA OFF · {minutes}m {secs:02d}s · ~{kwh:.2f} kWh · ~{price} · ended around {clock(end)}."
        queue(db, start, "stop", now, text)


def observe(db, raw, now, source, settings):
    s = normalize(raw, now)
    s.update(source=source, eta=None)
    previous = get(db, "state", {})
    if s["reported"] < previous.get("reported", 0):
        raise ValueError("Controller time moved backwards")
    if not s["valid"]:
        put(db, "state", s)
        return s
    start, stamp, phase, temp = s["start"], s["reported"], s["phase"], s["temp"]
    active = phase == "active"
    enabled = settings.get("alerts_enabled", False)
    last = db.execute("SELECT * FROM samples ORDER BY observed DESC LIMIT 1").fetchone()
    period = 900 if phase == "idle" else 60
    changed = not last or phase != last["session"] or start != last["start"]
    crossed = active and last and temp > HOT and last["temp_c"] <= HOT
    if changed or crossed or now - last["observed"] >= period - 3:
        db.execute(
            "INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?,?,?)",
            (now, stamp, temp, phase, start, s["target"], s["duration"], source),
        )
    row = db.execute(
        "SELECT * FROM sessions WHERE ended IS NULL ORDER BY start DESC LIMIT 1"
    ).fetchone()
    if row and (not active or row["start"] != start):
        if stamp < row["last_on"]:
            raise ValueError("Out of order")
        end = min(stamp, start) if active else stamp
        if phase == "ended" and row["start"] == start:
            end = start + s["duration"]
        # Preserve the final active reading even if shutoff came just before
        # the next one-minute sample. Never fabricate an observation.
        if (
            previous.get("phase") == "active"
            and previous.get("valid")
            and previous.get("start") == row["start"]
            and previous.get("reported") == row["last_on"]
            and last
            and previous["reported"] > last["reported"]
            and previous["checked"] < now
        ):
            db.execute(
                "INSERT OR IGNORE INTO samples VALUES(?,?,?,?,?,?,?,?)",
                (
                    previous["checked"],
                    previous["reported"],
                    previous["temp"],
                    "active",
                    row["start"],
                    previous["target"],
                    previous["duration"],
                    previous["source"],
                ),
            )
        close_session(db, row, end, now, "replaced" if active else phase, enabled)
        row = None
    if active:
        planned = start + s["duration"]
        if not row:
            db.execute(
                """INSERT OR IGNORE INTO sessions
            (start,last_on,planned_end,initial_c,peak_c,rate,time_of_day,heater_kw)
            VALUES(?,?,?,?,?,?,?,?)""",
                (
                    start,
                    stamp,
                    planned,
                    temp,
                    temp,
                    settings.get("rate", RATE),
                    int(settings.get("time_of_day", False)),
                    settings.get("heater_kw", HEATER_KW),
                ),
            )
        db.execute(
            """UPDATE sessions SET last_on=max(last_on,?),planned_end=?,peak_c=max(peak_c,?),
                   hot_at=CASE WHEN hot_at IS NULL AND ?>80 THEN ? ELSE hot_at END
                   WHERE start=? AND ended IS NULL""",
            (stamp, planned, temp, temp, stamp, start),
        )
        row = db.execute(
            "SELECT * FROM sessions WHERE start=? AND ended IS NULL", (start,)
        ).fetchone()
        eta = estimate(db, s)
        s["eta"] = eta
        if enabled and row and stamp - start > 120 and now < planned:
            if not row["notified"]:
                queue(
                    db,
                    start,
                    "start",
                    now,
                    f"SAUNA ON · Started {clock(start)} · {temp:g}°C. " + eta["text"] + ".",
                )
                db.execute(
                    "UPDATE sessions SET notified=1,next_update=? WHERE start=?", (now + 600, start)
                )
            elif row["hot_at"] is None and now >= row["next_update"] and s["target"] > 80:
                queue(db, start, "eta", now, f"SAUNA HEATING · {temp:g}°C. " + eta["text"] + ".")
                db.execute("UPDATE sessions SET next_update=? WHERE start=?", (now + 600, start))
    put(db, "state", s)
    return s
