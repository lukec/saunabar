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
ETA_INTERVAL = 5 * 60
VISIT_GAP = 5 * 60
SIMILAR_CABIN = 8
SIMILAR_OUTDOORS = 6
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
CREATE TABLE IF NOT EXISTS weather (
  grid TEXT NOT NULL, hour INTEGER NOT NULL, temp_c REAL NOT NULL, fetched INTEGER NOT NULL,
  PRIMARY KEY(grid,hour));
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


def outdoor_c(db, stamp):
    """Use the hour of the visit or, if missing, at most the previous hour."""
    location = get(db, "weather_grid")
    if not location:
        return None
    hour = stamp // 3600 * 3600
    row = db.execute(
        """SELECT temp_c FROM weather WHERE grid=? AND hour BETWEEN ? AND ?
           ORDER BY hour DESC LIMIT 1""",
        (location, hour - 3600, hour),
    ).fetchone()
    return row[0] if row else None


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


def visit_groups(db, through=None):
    """Yield visits newest first, each containing the original runs newest first."""
    rows = db.execute(
        "SELECT * FROM sessions WHERE start<=? ORDER BY start DESC",
        (through if through is not None else 2**63 - 1,),
    )
    group = []
    for run in rows:
        if group:
            end = run["ended"]
            if end is None or not 0 <= group[-1]["start"] - end <= VISIT_GAP:
                yield group
                group = []
        group.append(run)
    if group:
        yield group


def visit_summary(runs):
    """Sum individually priced heater runs. Never charge for the pauses."""
    first, last = runs[-1], runs[0]
    runtime = 0
    kwh = amount = 0.0
    for run in runs:
        end = run["ended"]
        if end is None:
            end = run["last_on"]
            energy, price = cost(
                run["start"], end, run["rate"], bool(run["time_of_day"]), run["heater_kw"]
            )
        else:
            energy, price = run["kwh"], run["cost_cad"]
        runtime += end - run["start"]
        kwh += energy
        amount += price
    elapsed = (last["ended"] or last["last_on"]) - first["start"]
    return {
        "start": first["start"],
        "ended": last["ended"],
        "last_on": last["last_on"],
        "run_count": len(runs),
        "runtime_seconds": runtime,
        "pause_seconds": elapsed - runtime,
        "initial_c": first["initial_c"],
        "peak_c": max(r["peak_c"] for r in runs),
        "hot_at": min((r["hot_at"] for r in runs if r["hot_at"] is not None), default=None),
        "kwh": round(kwh, 5),
        "cost_cad": round(amount, 6),
    }


def visit_history(db, limit, *, completed_only=False):
    visits = []
    for runs in visit_groups(db):
        if completed_only and runs[0]["ended"] is None:
            continue
        visit = visit_summary(runs)
        visit["outdoor_c"] = outdoor_c(db, visit["start"])
        visits.append(visit)
        if len(visits) >= limit:
            break
    return visits


def sensor_step(levels):
    increments = [b[1] - a[1] for a, b in zip(levels, levels[1:])]
    if len(increments) >= 2:
        step = min(increments)
        if 0.1 <= step <= 4 and all(math.isclose(d / step, round(d / step)) for d in increments):
            return step
    return None


def hot_reading(levels, step=None):
    """First report that triggers READY, e.g. 76 -> 80 or 78 -> 82."""
    step = sensor_step(levels) or step
    if not step:
        return HOT
    temp = levels[-1][1]
    return temp + step * math.ceil((HOT - temp) / step - 1e-8)


def curve_seconds(levels, start):
    """Predict seconds remaining at the first report of the current level."""
    at, temp = levels[-1]
    goal = hot_reading(levels)
    # Skip the cold sensor's initial delay and the rapid startup transient.
    points = [(t - at, c - temp) for t, c in levels[1:] if t >= start + 360]
    if len(points) < 6 or -points[0][1] < 16:
        # A short extrapolation is reasonable even on a warm restart. Don't
        # project a single early jump across the entire cold-to-hot range.
        elapsed, rise = at - levels[0][0], temp - levels[0][1]
        if len(levels) >= 3 and elapsed >= 90 and goal - temp <= min(8, rise):
            return elapsed * (goal - temp) / rise
        return None

    # Fit elapsed time as a function of temperature. k=0 is constant speed.
    # Positive k makes each additional degree take longer. Compare a few
    # broad shapes instead of fitting a sensitive exponent to minute samples.
    def fit(k):
        def x(delta):
            return math.expm1(k * delta) / k if k else delta

        xs = [x(delta) for _, delta in points]
        mean = sum(xs) / len(xs)
        slope = sum((v - mean) * t for v, (t, _) in zip(xs, points)) / sum(
            (v - mean) ** 2 for v in xs
        )
        intercept = sum(t for t, _ in points) / len(points) - slope * mean
        error = sum((t - intercept - slope * v) ** 2 for v, (t, _) in zip(xs, points))
        return error, slope * x(goal - temp)

    # Bound the search to slowdowns up to roughly a doubling of time per
    # degree for each 15°C rise. With noisy data, several shapes can fit the
    # readings equally well but give very different finish times.
    fits = [fit(i / 256) for i in range(13)]
    error, best = min(fits)
    # Heuristic for near ties. Allow one extra residual of two standard
    # deviations (at least four seconds) in the sum of squared errors.
    tolerance = max(4, 2 * math.sqrt(error / (len(points) - 2)))
    plausible = [seconds for e, seconds in fits if e <= error + tolerance**2]
    return best if max(plausible) - min(plausible) <= 600 else None


def rising_levels(points):
    """Keep first arrivals through READY, excluding later thermostat cycles."""
    levels = []
    for t, c in points:
        if not levels or c > levels[-1][1]:
            levels.append((t, c))
            if c >= HOT:
                break
    return levels


def arrival(levels, temp):
    """Interpolate between reports, allowing one small step beyond the last."""
    if temp < levels[0][1] or temp > levels[-1][1] + 4:
        return None
    for (t0, c0), (t1, c1) in zip(levels, levels[1:]):
        if temp <= c1 or c1 == levels[-1][1]:
            return t0 + (temp - c0) * (t1 - t0) / (c1 - c0)
    return None


def prior_warmups(db, start, initial):
    """A timer change can split a single climb across several run IDs."""
    outside = outdoor_c(db, start)
    candidates = []
    for runs in visit_groups(db, start - 1):
        first, last = runs[-1], runs[0]
        if last["ended"] is None or last["ended"] > start:
            continue
        if first["initial_c"] is None or first["initial_c"] >= HOT:
            continue
        if not any(r["peak_c"] is not None and r["peak_c"] >= HOT for r in runs):
            continue
        delta = abs(first["initial_c"] - initial)
        past = outdoor_c(db, first["start"]) if outside is not None else None
        similar_weather = past is not None and abs(past - outside) <= SIMILAR_OUTDOORS
        candidates.append((delta, similar_weather, first["start"], last["ended"]))

    def rank(candidate):
        # A warm cabin on a cold day must not be mistaken for a cold start.
        # Prefer similar weather within each class, newest first on ties.
        delta, similar_weather, _, _ = candidate
        return delta > SIMILAR_CABIN, not similar_weather, delta

    for _, similar_weather, prior, ended in sorted(candidates, key=rank)[:5]:
        points = db.execute(
            """SELECT reported,temp_c FROM samples WHERE start BETWEEN ? AND ?
               AND session='active' AND reported BETWEEN ? AND ? AND target>?
               ORDER BY reported""",
            (prior, ended, prior, ended, HOT),
        )
        history = rising_levels(points)
        if len(history) >= 2 and history[-1][1] >= HOT:
            yield history, similar_weather


def rough_seconds(levels, goal, seconds_per_degree):
    """Hold the early guess through fast jumps, but allow for slow starts."""
    first, initial = levels[0]
    reached, temp = levels[-1]
    # Even a nearly hot cabin may take a few minutes to report its first rise.
    if temp == initial:
        return max(240, (goal - initial) * seconds_per_degree)
    return max(
        (goal - initial) * seconds_per_degree - (reached - first),
        (goal - temp) * seconds_per_degree,
    )


def history_seconds(db, start, levels):
    """Prefer comparable starts. Otherwise borrow a rough pace from other runs."""
    initial = levels[0][1]
    reached, temp = levels[-1]
    matches, rough = [], []
    for history, similar_weather in prior_warmups(db, start, initial):
        t0, c0 = history[0]
        th, ch = history[-1]
        goal = hot_reading(levels, sensor_step(history))
        # With similar starts, compare equal rises. The sensor can report
        # 2, 6, ... 82 one day and 4, 8, ... 80 the next.
        offset = c0 - initial
        if abs(offset) <= SIMILAR_CABIN:
            here = arrival(history, temp + offset)
            finish = arrival(history, goal + offset)
            if here is not None and finish is not None and finish > here:
                matches.append((similar_weather, finish - here))
                continue

        # A warm restart skips much of the climb. Start with the average
        # seconds per degree, then time the same stretch of the older curve
        # at today's pace, skipping the initial sensor delay.
        if ch - c0 < 16:
            continue
        if len(levels) >= 5 and temp - levels[1][1] >= 16:
            anchor = arrival(history, levels[1][1])
            here = arrival(history, temp)
            finish = arrival(history, goal)
            if None not in (anchor, here, finish) and anchor < here < finish:
                seconds = (finish - here) * (reached - levels[1][0]) / (here - anchor)
                rough.append((similar_weather, seconds))
                continue
        rough.append((similar_weather, rough_seconds(levels, goal, (th - t0) / (ch - c0))))
    if matches or rough:
        choices = matches or rough
        seasonal = [seconds for similar, seconds in choices if similar]
        return median(
            seasonal or [seconds for _, seconds in choices]
        ), "history" if matches else "rough"
    # With no usable history, assume 1.5°C/min until there is a reliable fit.
    return rough_seconds(levels, hot_reading(levels), 40), "rough"


def estimate(db, state, visit_start=None):
    """Use only controller reports available by this point in the warm-up."""
    if state["phase"] != "active" or not state["valid"]:
        return None
    temp, stamp, start = state["temp"], state["reported"], state["start"]
    if state["fault"]:
        return {"at": None, "text": "Controller fault. ETA unavailable", "basis": "fault"}
    if temp >= HOT:
        return {"at": stamp, "text": "80°C reached", "basis": "measured"}
    if state["target"] <= HOT:
        return {"at": None, "text": "Target is at or below 80°C", "basis": "target"}
    origin = visit_start if visit_start is not None else start
    points = list(
        db.execute(
            """SELECT reported,avg(temp_c) FROM samples
               WHERE start BETWEEN ? AND ? AND session='active'
               AND reported>=? AND reported<? AND observed<=?
               GROUP BY reported ORDER BY reported""",
            (origin, start, origin, stamp, state["checked"]),
        )
    )
    points.append((stamp, temp))
    levels = rising_levels(points)
    reached, peak = levels[-1]
    # A coarse controller may hold the same value for several minutes near
    # the top. Allow longer steps as the observed rate slows, up to 15 min.
    gaps = [b[0] - a[0] for a, b in zip(levels, levels[1:])]
    patience = max(300, min(900, 2.5 * median(gaps[-3:]))) if gaps else 300
    if temp < peak or stamp - reached >= patience:
        return {"at": None, "text": "Temperature stalled or fell. ETA uncertain", "basis": "flat"}

    remaining, basis = history_seconds(db, origin, levels)
    live = curve_seconds(levels, origin)
    if live is not None and basis == "history":
        # Lean on matched history early, then give today's pace more weight.
        weight = min(0.8, (reached - origin) / 2400)
        remaining = remaining * (1 - weight) + live * weight
        basis = "history + curve"
    elif live is not None:
        remaining, basis = live, "curve"
    eta = reached + round(remaining)
    if eta <= max(stamp, state["checked"]):
        return {
            "at": None,
            "text": "Waiting for a temperature rise. ETA uncertain",
            "basis": "flat",
        }
    text = "80°C around " + clock(eta + 30)
    if basis == "rough":
        text += " (rough guess)"
    if eta >= start + state["duration"]:
        if eta - stamp <= 7200:
            text += " if heating continues past the timer"
        else:
            text = "80°C unlikely before the timer ends"
    return {"at": eta, "text": text, "basis": basis}


def queue(db, start, kind, when, text):
    db.execute(
        "INSERT OR IGNORE INTO outbox(session_start,kind,due,message) VALUES(?,?,?,?)",
        (start, kind, when, text),
    )


def continue_alerts(db, start):
    """Avoid telling the user the sauna is off when a restart is already visible."""
    runs = next(visit_groups(db, start))
    if len(runs) == 1:
        return
    prior = runs[1]
    cancelled = db.execute(
        """UPDATE outbox SET status='superseded' WHERE session_start=?
           AND kind='stop' AND status='pending'""",
        (prior["start"],),
    ).rowcount
    # No intermission was announced. Continue the previous notification cadence.
    if prior["notified"] and (cancelled or prior["ended_reason"] == "replaced"):
        db.execute(
            "UPDATE sessions SET notified=1,next_update=? WHERE start=?",
            (prior["next_update"], start),
        )


def queue_ready(db, row, now, visit_start):
    """Time the first threshold report from the beginning of the visit."""
    if row["notified"] and row["next_update"] is None:
        return
    start = row["start"]
    first = db.execute(
        """SELECT reported, temp_c FROM samples WHERE start=? AND session='active'
           AND temp_c>=? ORDER BY reported LIMIT 1""",
        (start, HOT),
    ).fetchone()
    if not first:
        return
    stamp, temp = first
    minutes, seconds = divmod(stamp - visit_start, 60)
    origin = "visit start" if visit_start != start else "start"
    text = f"SAUNA READY · {temp:g}°C at {clock(stamp)} · {minutes}m {seconds:02d}s from {origin}."
    db.execute(
        """UPDATE outbox SET status='superseded' WHERE session_start=?
           AND kind='eta' AND status='pending'""",
        (start,),
    )
    queue(db, start, "ready", now, text)
    # No more estimates, even if the temperature subsequently dips.
    db.execute("UPDATE sessions SET notified=1,next_update=NULL WHERE start=?", (start,))


def close_session(db, row, end, now, reason, enabled):
    start = row["start"]
    end = max(row["last_on"], min(end, row["planned_end"]))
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
    # A brief final run can also inherit an already announced visit if the
    # earlier OFF never went out. It still needs one closing message.
    if enabled and reason != "replaced" and (row["last_on"] - start > 120 or row["notified"]):
        visit = visit_summary(next(visit_groups(db, start)))
        minutes, secs = divmod(visit["runtime_seconds"], 60)
        kwh, amount = visit["kwh"], visit["cost_cad"]
        count = visit["run_count"]
        total = f" total across {count} runs" if count > 1 else ""
        warning = ""
        if visit["peak_c"] < HOT:
            sample = db.execute(
                """SELECT target FROM samples WHERE start=? AND session='active'
                   ORDER BY reported DESC LIMIT 1""",
                (start,),
            ).fetchone()
            if sample and sample["target"] >= HOT:
                event = "Timer ended" if end == row["planned_end"] else "Stopped"
                warning = f"{event} below 80°C (peak {visit['peak_c']:g}°C) · "
        price = f"{amount * 100:.1f} cents" if amount < 0.1 else f"CA${amount:.2f}"
        text = (
            f"SAUNA OFF · {warning}{minutes}m {secs:02d}s{total} · "
            f"~{kwh:.2f} kWh · ~{price} · ended around {clock(end)}."
        )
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
    crossed = active and last and (last["temp_c"] < HOT <= temp or last["temp_c"] == HOT < temp)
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
        # The controller can replace a timer twice around the first hot
        # reading. Carry an unsent READY forward while the visit is still hot.
        if (
            active
            and enabled
            and not s["fault"]
            and temp >= HOT
            and row["last_on"] <= start <= row["planned_end"] + VISIT_GAP
        ):
            db.execute(
                """UPDATE outbox SET session_start=? WHERE session_start=?
                   AND kind='ready' AND status='pending' AND attempts=0""",
                (start, row["start"]),
            )
        close_session(db, row, end, now, "replaced" if active else phase, enabled)
        row = None
    if active:
        planned = start + s["duration"]
        if not row:
            inserted = db.execute(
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
            if inserted.rowcount:
                continue_alerts(db, start)
        db.execute(
            """UPDATE sessions SET last_on=max(last_on,?),planned_end=?,peak_c=max(peak_c,?),
                   hot_at=CASE WHEN hot_at IS NULL AND ?>80 THEN ? ELSE hot_at END
                   WHERE start=? AND ended IS NULL""",
            (stamp, planned, temp, temp, stamp, start),
        )
        row = db.execute(
            "SELECT * FROM sessions WHERE start=? AND ended IS NULL", (start,)
        ).fetchone()
        runs = next(visit_groups(db, start))
        eta = estimate(db, s, runs[-1]["start"])
        s["eta"] = eta
        # READY can coincide with a timer replacement. An uninterrupted
        # visit that already announced ON passed the two-minute gate.
        continued_hot = row and row["notified"] and temp >= HOT and not s["fault"]
        if enabled and row and (continued_hot or stamp - start > 120) and now < planned:
            already_hot = any(r["peak_c"] >= HOT for r in runs[1:])
            if temp >= HOT and runs[-1]["initial_c"] < HOT and not already_hot and not s["fault"]:
                queue_ready(db, row, now, runs[-1]["start"])
            elif not row["notified"]:
                resumed = any(r["notified"] for r in runs[1:])
                title = "Resumed at" if resumed else "Started"
                message = f"SAUNA ON · {title} {clock(start)} · {temp:g}°C."
                if not already_hot:
                    message += " " + eta["text"] + "."
                queue(db, start, "start", now, message)
                db.execute(
                    "UPDATE sessions SET notified=1,next_update=? WHERE start=?",
                    (now + ETA_INTERVAL if temp < HOT and not already_hot else None, start),
                )
            elif (
                not already_hot
                and temp < HOT
                and row["hot_at"] is None
                and row["next_update"] is not None
                and now >= row["next_update"]
                and s["target"] > HOT
            ):
                queue(db, start, "eta", now, f"SAUNA HEATING · {temp:g}°C. " + eta["text"] + ".")
                db.execute(
                    "UPDATE sessions SET next_update=? WHERE start=?", (now + ETA_INTERVAL, start)
                )
    put(db, "state", s)
    return s
