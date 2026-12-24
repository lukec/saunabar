"""Optional hourly outdoor estimates for a coarse location. No Nootka data is sent."""

import json
import math
import sqlite3
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

import monitor

URL = "https://api.open-meteo.com/v1/forecast"


def grid(latitude, longitude):
    lat, lon = float(latitude), float(longitude)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Invalid location")
    return f"{lat:.2f},{lon:.2f}"


def fetch(location, now, days):
    lat, lon = location.split(",")
    query = urlencode(
        {
            "latitude": lat,
            "longitude": lon,
            "hourly": "temperature_2m",
            "timeformat": "unixtime",
            "past_days": days,
            "forecast_days": 1,
        }
    )
    with urlopen(URL + "?" + query, timeout=4) as response:
        data = json.loads(response.read(65536))
    units = data["hourly_units"]
    if units["time"] != "unixtime" or units["temperature_2m"] != "°C":
        raise ValueError("Unexpected weather units")
    hours, values = data["hourly"]["time"], data["hourly"]["temperature_2m"]
    if len(hours) != len(values):
        raise ValueError("Mismatched weather series")
    return [
        (location, hour, c, now)
        for hour, c in zip(hours, values)
        if type(hour) is int
        and hour % 3600 == 0
        and now - (days + 1) * 86400 <= hour <= now
        and type(c) in (int, float)
        and math.isfinite(c)
        and -90 <= c <= 65
    ]


def refresh(db, now):
    """Run after the monitor and delivery. Never hold a DB lock over the network."""
    try:
        location = monitor.get(db, "weather_grid")
        if not location:
            return
        hour = now // 3600 * 3600
        latest = db.execute("SELECT max(hour) FROM weather WHERE grid=?", (location,)).fetchone()[0]
        if latest == hour or now - monitor.get(db, "weather_attempt", 0) < 600:
            return
        with db:
            monitor.put(db, "weather_attempt", now)
        # Fill recent visits on activation or after a long outage.
        days = 14 if latest is None or hour - latest > 86400 else 1
        rows = fetch(location, now, days)
        with db:
            db.executemany(
                "INSERT OR IGNORE INTO weather(grid,hour,temp_c,fetched) VALUES(?,?,?,?)", rows
            )
    except (HTTPException, OSError, ValueError, TypeError, KeyError, OverflowError, sqlite3.Error):
        # Estimates can always fall back to cabin readings alone.
        return
