"""Offline tests for hourly outdoor estimates and weather-aware replay."""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import cloud
import monitor
import sauna
import weather
from test_saunabar import T, raw

H = T // 3600 * 3600
GRID = "45.50,-73.57"


def response(hours, temperatures, units="°C"):
    return io.BytesIO(
        json.dumps(
            {
                "hourly_units": {"time": "unixtime", "temperature_2m": units},
                "hourly": {"time": hours, "temperature_2m": temperatures},
            }
        ).encode()
    )


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.db = monitor.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_city_grid_opt_in_cache_and_off(self):
        with (
            patch.object(
                weather, "urlopen", return_value=response([H - 3600, H, H + 3600], [-2.5, 0.0, 9.0])
            ) as request,
            patch("time.time", return_value=H + 200),
        ):
            weather.refresh(self.db, H + 10)
            self.assertIn("off", sauna.weather_setting(self.db, []))
            request.assert_not_called()
            self.assertIn("0°C", sauna.weather_setting(self.db, ["45.501", "-73.572"]))
            self.assertEqual(monitor.get(self.db, "weather_grid"), GRID)
            weather.refresh(self.db, H + 3000)
            request.assert_called_once()
            query = parse_qs(urlparse(request.call_args.args[0]).query)
            self.assertEqual(
                query,
                {
                    "latitude": ["45.50"],
                    "longitude": ["-73.57"],
                    "hourly": ["temperature_2m"],
                    "timeformat": ["unixtime"],
                    "past_days": ["14"],
                    "forecast_days": ["1"],
                },
            )
            self.assertEqual(monitor.outdoor_c(self.db, H - 1), -2.5)
            self.assertEqual(monitor.outdoor_c(self.db, H), 0.0)
            self.assertEqual(monitor.outdoor_c(self.db, H + 3600), 0.0)
            self.assertIsNone(monitor.outdoor_c(self.db, H + 7200))
            sauna.weather_setting(self.db, ["off"])
            weather.refresh(self.db, H + 7200)
            self.assertIsNone(monitor.outdoor_c(self.db, H))
            request.assert_called_once()

    def test_rejects_invalid_or_missing_coordinates(self):
        with patch.object(weather, "urlopen") as request:
            for args in [
                ["0"],
                ["0", "0", "0"],
                ["inf", "0"],
                ["0", "nan"],
                ["0", "-181"],
                ["91", "0"],
            ]:
                with self.assertRaises(cloud.Problem):
                    sauna.weather_setting(self.db, args)
            request.assert_not_called()

    def test_outage_and_malformed_data_leave_cabin_forecast_available(self):
        monitor.put(self.db, "weather_grid", GRID)
        with patch.object(
            weather,
            "urlopen",
            side_effect=[
                TimeoutError(),
                response([H], [32], "°F"),
                response([H], [None]),
                response([H], [300]),
                response([H], [3.5]),
            ],
        ) as request:
            for n in (0, 60, 600, 1200, 1800):
                weather.refresh(self.db, H + n)
                self.assertIsNone(monitor.outdoor_c(self.db, H))
            self.assertEqual(request.call_count, 4)
            state = monitor.observe(self.db, raw(H, start=H), H, "API", {})
            self.assertEqual(state["eta"]["basis"], "rough")
            weather.refresh(self.db, H + 2400)
            self.assertEqual(monitor.outdoor_c(self.db, H), 3.5)

    def test_similar_weather_breaks_tie_between_identical_cabin_starts(self):
        monitor.put(self.db, "weather_grid", GRID)
        for start, seconds, outside in [(H, 2300, 3), (H + 86400, 1700, 24)]:
            self.db.execute("INSERT INTO weather VALUES(?,?,?,?)", (GRID, start, outside, start))
            for t, c in [(0, 32), (seconds, 80)]:
                monitor.observe(self.db, raw(start + t, start=start, temp=c), start + t, "API", {})
            monitor.observe(self.db, raw(start + 3000, phase="idle"), start + 3000, "API", {})
        visits = monitor.visit_history(self.db, 2)
        self.assertEqual([v["outdoor_c"] for v in visits], [24, 3])
        self.assertEqual([v["initial_c"] for v in visits], [32, 32])
        today = H + 172800
        for outside, seconds in [(None, 2000), (4, 2300), (22, 1700), (13, 2000)]:
            if outside is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO weather VALUES(?,?,?,?)", (GRID, today, outside, today)
                )
            self.assertEqual(
                monitor.history_seconds(self.db, today, [(today, 32)]), (seconds, "history")
            )
        monitor.put(self.db, "weather_grid", "0.00,0.00")
        self.assertIsNone(monitor.outdoor_c(self.db, today))
        self.assertEqual(monitor.history_seconds(self.db, today, [(today, 32)]), (2000, "history"))

    def test_weather_runs_after_delivery_and_outside_tick_lock(self):
        events = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(cloud, "ROOT", Path(tmp)),
            patch.object(sauna, "ROOT", Path(tmp)),
            patch.object(sauna, "DB", Path(tmp) / "test.sqlite"),
            patch.object(sys, "argv", ["sauna", "service"]),
            patch.object(sauna, "tick", return_value={"pending": 1, "valid": False}),
            patch.object(sauna, "deliver", side_effect=lambda db: events.append("delivery")),
            patch.object(weather, "refresh") as refresh,
        ):

            def probe(db, now):
                with cloud.locked("tick"):
                    self.assertFalse(db.in_transaction)
                    events.append("weather")

            refresh.side_effect = probe
            self.assertEqual(sauna.main(), 0)
        self.assertEqual(events, ["delivery", "weather"])
