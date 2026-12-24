"""Offline tests. All contacts with macOS Keychain, SMS and the controller are mocked."""

import fcntl
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import cloud
import monitor
import sauna
import sms

T = 1780000000


def raw(stamp, temp=8, phase="active", start=T, target=85, duration=3600, err=""):
    if phase == "idle":
        duration = start = target = 0
    return {
        "current_epoch_seconds": stamp,
        "current_temperature_c": temp,
        "sauna_error": err,
        "start_epoch_seconds": start,
        "target_temperature_c": target,
        "session_duration_seconds": duration,
    }


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.db = monitor.connect(":memory:")
        self.addCleanup(self.db.close)

    def add(self, n, **kw):
        with self.db:
            return monitor.observe(
                self.db, raw(T + n, **kw), T + n, "API", {"alerts_enabled": True}
            )

    def queued(self):
        return [r[0] for r in self.db.execute("select kind from outbox order by id")]

    def test_interval(self):
        for n in range(0, 1801, 60):
            self.add(n, phase="idle")
        for n in range(1801, 1982, 5):
            self.add(n, start=T + 1801)
        self.assertEqual(
            [
                (r[0] - T, r[1])
                for r in self.db.execute("select observed,session from samples order by observed")
            ],
            [
                (0, "idle"),
                (900, "idle"),
                (1800, "idle"),
                (1801, "active"),
                (1861, "active"),
                (1921, "active"),
                (1981, "active"),
            ],
        )

    def test_exact_two_minutes(self):
        self.add(0)
        self.add(120)
        self.add(180, phase="idle")
        self.assertEqual(self.queued(), [])

    def test_start_eta_and_stop(self):
        for n in [0, 60, 120, 180, 180, 240, 479]:
            self.add(n, temp=8 + n / 30)
        self.assertEqual(self.queued(), ["start"])
        self.add(480, temp=24)
        self.add(779, temp=33)
        self.assertEqual(self.queued(), ["start", "eta"])
        self.assertEqual(self.add(780, temp=80)["eta"]["basis"], "measured")
        self.assertEqual(self.queued(), ["start", "eta", "ready"])
        self.assertIn(
            "80°C", self.db.execute("SELECT message FROM outbox WHERE kind='ready'").fetchone()[0]
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM outbox WHERE kind='eta'").fetchone()[0],
            "superseded",
        )
        self.assertEqual(self.add(1440, temp=81)["eta"]["basis"], "measured")
        self.assertEqual(self.db.execute("SELECT hot_at FROM sessions").fetchone()[0], T + 1440)
        self.add(2100, temp=79)
        self.add(2400, phase="idle")
        self.add(2460, phase="idle")
        self.assertEqual(self.queued(), ["start", "eta", "ready", "stop"])
        row = self.db.execute("select message from outbox where kind='stop'").fetchone()
        self.assertIn("40m 00s", row[0])
        self.assertIn("CA$0.68", row[0])
        for r in self.db.execute("select message from outbox"):
            self.assertLessEqual(len(sms.prepare(r[0])), 155)

    def test_five_minute_updates_do_not_burst_after_a_late_poll(self):
        for n in [0, 121, 420, 421, 421, 720, 721, 1540, 1541, 1839, 1840]:
            self.add(n, temp=10 + n // 40)
        self.assertEqual(
            [r[0] - T for r in self.db.execute("SELECT due FROM outbox ORDER BY id")],
            [121, 421, 721, 1540, 1840],
        )

    def test_ready_timing_uses_first_controller_report_not_poll_or_delivery(self):
        self.add(0, temp=2)
        self.add(180, temp=6)
        self.add(3090, temp=78)
        # Crossing less than one sample interval after the previous observation.
        with self.db:
            monitor.observe(
                self.db, raw(T + 3107, temp=82), T + 3135, "API", {"alerts_enabled": True}
            )
        self.add(3180, temp=82)
        self.add(3240, temp=78)
        self.add(3300, temp=82)
        self.assertEqual(self.queued().count("ready"), 1)
        message = self.db.execute("SELECT message FROM outbox WHERE kind='ready'").fetchone()[0]
        self.assertEqual(
            message, f"SAUNA READY · 82°C at {monitor.clock(T + 3107)} · 51m 47s from start."
        )
        self.assertTrue(sms.prepare(message).startswith("SAUNA READY - 82 C"))

    def test_ready_respects_two_minute_rule_and_no_fake_time_for_hot_start(self):
        self.add(0, temp=78)
        self.add(90, temp=80)
        self.add(120, temp=82)
        self.assertEqual(self.queued(), [])
        self.add(180, temp=82)
        self.assertEqual(self.queued(), ["ready"])
        self.assertIn("1m 30s", self.db.execute("SELECT message FROM outbox").fetchone()[0])
        self.add(240, phase="idle")
        self.db.execute("UPDATE outbox SET status='sent' WHERE kind='stop'")
        self.add(300, temp=82, start=T + 300)
        self.add(480, temp=82, start=T + 300)
        self.assertEqual(self.queued(), ["ready", "stop", "start"])
        self.assertIn(
            "Resumed",
            self.db.execute("SELECT message FROM outbox WHERE kind='start'").fetchone()[0],
        )

    def test_ready_requires_fresh_healthy_active_reading_and_alerts(self):
        self.add(0, temp=10)
        self.add(180, temp=26)
        monitor.observe(self.db, raw(T + 400, temp=82), T + 600, "API", {"alerts_enabled": True})
        self.add(780, temp=82, err="fault")
        monitor.observe(self.db, raw(T + 900, temp=82), T + 900, "API", {})
        self.assertEqual(self.queued(), ["start"])

    def test_stale_does_not_end_session(self):
        self.add(0)
        self.add(150)
        s = monitor.observe(self.db, raw(T + 160, phase="idle"), T + 900, "API", {})
        self.assertFalse(s["valid"])
        self.assertIsNone(self.db.execute("select ended from sessions").fetchone()[0])
        with self.assertRaises(ValueError):
            self.add(100)
        self.assertEqual(self.queued(), ["start"])

    def test_actual_target(self):
        self.assertEqual(self.add(0, target=80)["eta"]["basis"], "target")
        for n in (60, 120, 180, 240):
            self.add(n, target=80)
        self.add(840, target=80)
        self.assertEqual(self.queued(), ["start"])

    def test_scheduled_and_fault(self):
        s = self.add(1, start=T + 600)
        self.assertEqual(s["phase"], "scheduled")
        self.assertEqual(self.queued(), [])
        self.assertTrue(monitor.normalize(raw(T, err="fault"), T)["fault"])

    def test_forecast_and_history(self):
        # Start with a rough estimate, then replace it with the live fit.
        for n in range(0, 121, 60):
            state = self.add(n, temp=21 + n / 30)
        self.assertEqual(state["eta"]["basis"], "rough")
        self.assertEqual(state["eta"]["at"], T + 2400)
        for n in range(180, 901, 60):
            state = self.add(n, temp=21 + n / 30)
        self.assertEqual(state["eta"]["at"], T + 1800)
        self.add(1800, temp=81)
        self.add(2000, phase="idle")
        first = self.add(2500, temp=21, start=T + 2500)
        self.assertEqual(first["eta"]["basis"], "history")
        self.assertEqual(first["eta"]["at"], T + 4300)
        # An exact prior reading beats a nearby reading from a minute earlier.
        self.assertEqual(self.add(2560, temp=23, start=T + 2500)["eta"]["at"], T + 4300)

    def test_single_cold_jump_does_not_drive_the_start_message(self):
        for t, c in [(0, 2), (60, 2), (120, 2), (180, 6)]:
            s = self.add(t, temp=c)
        self.assertEqual(s["eta"]["basis"], "rough")
        self.assertEqual(s["eta"]["at"], T + 180 + (80 - 6) * 40)
        self.assertEqual(self.queued(), ["start"])
        message = self.db.execute("SELECT message FROM outbox").fetchone()[0]
        self.assertIn("rough guess", message)
        self.assertIn(monitor.clock(s["eta"]["at"] + 30), message)

    def test_rough_guess_survives_the_start_delay_on_a_nearly_hot_restart(self):
        initial = self.add(0, temp=78)["eta"]
        self.assertEqual(self.add(180, temp=78)["eta"], initial)
        self.assertGreater(initial["at"], T + 180)
        self.assertEqual(self.queued(), ["start"])
        self.assertIsNone(self.add(300, temp=78)["eta"]["at"])

    def test_reportable_threshold(self):
        self.assertEqual(monitor.hot_reading([(0, 66), (60, 70), (120, 78)]), 82)
        self.assertEqual(monitor.hot_reading([(0, 68), (60, 72), (120, 76)]), 80)
        self.assertEqual(monitor.hot_reading([(0, 78), (60, 79), (120, 80)]), 80)
        self.assertEqual(monitor.hot_reading([(0, 78), (60, 78.5), (120, 79)]), 80)

    def test_ambiguous_early_curve_defers_to_history_when_available(self):
        # With minute-rounded times these early levels can support several
        # very different extrapolations. Neither warrants a precise ETA.
        steps = [(60 * m, 14 + 4 * i) for i, m in enumerate([0, 6, 7, 9, 10, 12, 14])]
        self.assertIsNone(monitor.curve_seconds(steps, 0))
        for offset in (0, 4000):
            for t, temp in steps:
                eta = self.add(offset + t, temp=temp, start=T + offset)["eta"]
            if not offset:
                self.assertEqual(eta["basis"], "rough")
                self.assertGreater(eta["at"], T + t)
                self.add(3300, temp=82)
                self.add(3600, phase="idle")
            else:
                self.assertEqual(eta["basis"], "history")
                self.assertEqual(eta["at"], T + offset + 3300)

    def test_slowing_heat_and_repeated_readings(self):
        # Synthetic 4-degree reports, with successively longer intervals.
        for m, c in [
            (0, 6),
            (3, 10),
            (6, 18),
            (7, 22),
            (8, 26),
            (10, 30),
            (11, 34),
            (13, 38),
            (15, 42),
            (17, 46),
            (19, 50),
            (22, 54),
            (25, 58),
            (29, 62),
            (33, 66),
        ]:
            s = self.add(m * 60, temp=c)
        self.assertEqual(s["eta"]["basis"], "curve")
        self.assertGreater(s["eta"]["at"], T + 50 * 60)
        self.assertLess(s["eta"]["at"], T + 60 * 60)
        for m in (34, 35, 36, 37, 38):
            self.assertEqual(self.add(m * 60, temp=66)["eta"], s["eta"])
        self.assertIsNone(self.add(46 * 60, temp=66)["eta"]["at"])

    def test_early_history_uses_first_arrival_and_a_similar_cabin(self):
        self.add(0, temp=2)
        self.add(180, temp=6)
        self.add(240, temp=6)
        self.add(900, temp=42)
        self.add(3300, temp=82)
        self.add(3600, phase="idle")
        self.add(5000, temp=2, start=T + 5000)
        eta = self.add(5180, temp=6, start=T + 5000)["eta"]
        self.assertEqual(eta["basis"], "history")
        self.assertEqual(eta["at"], T + 5000 + 3300)
        self.assertEqual(eta, self.add(5240, temp=6, start=T + 5000)["eta"])
        self.assertIn(
            "around",
            self.db.execute(
                "SELECT message FROM outbox WHERE session_start=? AND kind='start'", (T + 5000,)
            ).fetchone()[0],
        )
        # A warm restart borrows the average pace until it has its own trend.
        self.add(5300, phase="idle")
        warm = self.add(6000, temp=42, start=T + 6000)["eta"]
        self.assertEqual(warm["basis"], "rough")
        self.assertEqual(warm["at"], T + 6000 + 1650)

    def test_matching_rise_accounts_for_different_reporting_steps_at_ready(self):
        # The first run reported 78 then 82. The new run will hit 80 on its
        # grid, after the same rise that previously took us to 78.
        for t, c in [(0, 2), (180, 6), (240, 10), (2800, 78), (3200, 82)]:
            self.add(t, temp=c)
        self.add(3600, phase="idle")
        self.add(4000, temp=4, start=T + 4000)
        eta = self.add(4180, temp=8, start=T + 4000)["eta"]
        self.assertEqual(eta["basis"], "history")
        self.assertEqual(eta["at"], T + 4000 + 2800)

    def test_warm_restart_scales_history_to_its_own_pace(self):
        # A completed run that ended at exactly READY is useful too.
        for t, c in [(0, 4), (180, 8), (600, 36), (1400, 56), (3000, 80)]:
            self.add(t, temp=c)
        self.add(3100, phase="idle")
        self.assertIsNone(self.db.execute("SELECT hot_at FROM sessions").fetchone()[0])
        for t, c in [(0, 32), (240, 36), (320, 40), (400, 44), (640, 56)]:
            eta = self.add(4000 + t, temp=c, start=T + 4000)["eta"]
        # 36 to 56 took half as long, so budget half of the final 1600s.
        self.assertEqual(eta["basis"], "rough")
        self.assertEqual(eta["at"], T + 4000 + 640 + 800)

    def test_median_of_similar_starts_ignores_outlier_and_different_cabin(self):
        for offset, initial, elapsed in [
            (0, 4, 2700),
            (4000, 4, 3200),
            (8000, 4, 2750),
            (12000, 36, 2100),
        ]:
            self.add(offset, temp=initial, start=T + offset)
            self.add(offset + elapsed, temp=80, start=T + offset)
            self.add(offset + elapsed + 60, temp=84, start=T + offset)
            self.add(offset + elapsed + 120, phase="idle")
        eta = self.add(16000, temp=4, start=T + 16000)["eta"]
        self.assertEqual(eta["basis"], "history")
        self.assertEqual(eta["at"], T + 16000 + 2750)

    def test_rough_estimate_respects_timer_and_controller_faults(self):
        eta = self.add(0, temp=2, duration=1200)["eta"]
        self.assertIn("rough guess", eta["text"])
        self.assertIn("past the timer", eta["text"])
        self.add(180, temp=6, duration=1200)
        self.assertLessEqual(
            len(sms.prepare(self.db.execute("SELECT message FROM outbox").fetchone()[0])), 155
        )
        self.assertIsNone(self.add(240, temp=10, err="fault")["eta"]["at"])

    def test_faster_live_pace_adjusts_the_historical_prediction(self):
        self.add(0, temp=21)
        self.add(900, temp=51)
        self.add(2400, temp=81)
        self.add(2500, phase="idle")
        for n in range(0, 901, 60):
            eta = self.add(3000 + n, temp=21 + n / 30, start=T + 3000)["eta"]
        self.assertEqual(eta["basis"], "history + curve")
        self.assertGreater(eta["at"], T + 3000 + 1800)
        self.assertLess(eta["at"], T + 3000 + 2400)

    def test_no_forecast_in_the_past_when_the_latest_report_is_delayed(self):
        self.add(0, temp=75)
        self.add(60, temp=77)
        late = monitor.observe(self.db, raw(T + 120, temp=79), T + 220, "API", {})
        self.assertTrue(late["valid"])
        self.assertIsNone(late["eta"]["at"])

    def test_replay_never_learns_from_the_future_or_a_short_session(self):
        early = self.add(0, temp=6)
        self.add(60, phase="idle")
        again = self.add(600, temp=6, start=T + 600)["eta"]
        self.assertEqual(again["basis"], "rough")
        self.assertEqual(again["at"], early["eta"]["at"] + 600)
        self.add(3000, temp=82, start=T + 600)
        self.add(3200, phase="idle")
        self.assertEqual(monitor.estimate(self.db, early), early["eta"])

    def test_warm_restart_can_use_a_short_trend_and_respects_timer(self):
        self.add(0, temp=70, duration=300)
        self.add(120, temp=74, duration=300)
        eta = self.add(240, temp=78, duration=300)["eta"]
        self.assertEqual(eta["at"], T + 360)
        self.assertIn("past the timer", eta["text"])
        self.assertIsNone(self.add(270, temp=74, duration=300)["eta"]["at"])

    def test_plateau(self):
        for t in range(0, 360, 60):
            s = self.add(t, temp=45)
        self.assertEqual(s["eta"]["basis"], "flat")

    def test_cost(self):
        self.assertEqual(monitor.cost(T, T + 3600), (7.2, 1.01376))
        self.assertEqual(monitor.cost(T, T + 3600, heater_kw=7.5), (6, 0.8448))
        self.assertEqual(monitor.cost(T, T + 3600, heater_kw=2.5), (2, 0.2816))
        p = int(datetime(2026, 12, 15, 15, 30).timestamp())
        self.assertEqual(monitor.cost(p, p + 3600, tod=True), (7.2, 1.19376))
        self.assertEqual(monitor.cost(p, p + 3600, tod=True, heater_kw=7.5), (6, 0.9948))

    def test_power_at_start_is_preserved_when_preference_changes(self):
        with self.db:
            monitor.observe(self.db, raw(T), T, "API", {"heater_kw": 7.5})
            self.add(1000, phase="idle")
            self.add(1100, start=T + 1100)
        rows = self.db.execute("SELECT heater_kw,kwh FROM sessions ORDER BY start").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(7.5, 1.66667), (9.0, None)])

    def test_old_session_keeps_original_rating_and_cost_after_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.sqlite3"
            db = sqlite3.connect(path)
            db.executescript(monitor.SCHEMA.replace(", heater_kw REAL NOT NULL", ""))
            db.execute(
                "INSERT INTO sessions(start,last_on,planned_end,ended,kwh,cost_cad) "
                "VALUES(1,3500,3601,3601,2,0.2816)"
            )
            db.commit()
            db.close()
            for _ in range(2):
                db = monitor.connect(path)
                row = db.execute("SELECT heater_kw,kwh,cost_cad FROM sessions").fetchone()
                self.assertEqual(tuple(row), (2.5, 2, 0.2816))
                db.close()

    def test_expiry_and_replacement(self):
        self.add(300, duration=900)
        self.add(1000, phase="idle")
        self.assertEqual(self.db.execute("select ended from sessions").fetchone()[0], T + 900)
        self.add(1300, start=T + 1050)
        self.add(1600, start=T + 1500)
        # The first stop hadn't been delivered. A subsequent run replacement
        # also shows active heat, so carry the prior schedule across both.
        self.assertEqual(self.queued(), ["start", "stop", "eta"])
        self.assertEqual(
            self.db.execute("SELECT status FROM outbox WHERE kind='stop'").fetchone()[0],
            "superseded",
        )
        self.assertEqual(monitor.visit_history(self.db, 1)[0]["run_count"], 3)
        self.add(1610, phase="idle")
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM outbox WHERE kind='stop' AND status='pending'"
            ).fetchone()[0],
            1,
        )

    def test_claim_once_after_restart(self):
        self.add(150)
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch("time.time", return_value=T + 150),
        ):
            r = sauna.alerts(self.db, "next")
            self.assertTrue(r["message"].startswith("SAUNA ON"))
            self.assertEqual(sauna.alerts(self.db, "next"), {})
            sauna.alerts(self.db, "sent", r["id"], "delivered")
            self.assertEqual(sauna.alerts(self.db, "next"), {})

    def test_unconfirmed_sms_never_retried(self):
        self.add(150)
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch("time.time", return_value=T + 150),
            patch.object(sauna, "config", return_value={"sms": True, "phone": "+12025550123"}),
            patch.object(sms, "send", side_effect=TimeoutError) as post,
        ):
            sauna.deliver(self.db)
            sauna.deliver(self.db)
            self.assertEqual(post.call_count, 1)
            self.assertEqual(
                self.db.execute("select status from outbox").fetchone()[0], "uncertain"
            )

    def test_scope_of_control(self):
        pair = {"access": "a", "device": 1}
        with patch.object(cloud, "owner", return_value=1), patch.object(cloud, "request") as req:
            for vals in [(29, 15), (91, 15), (85, 14), (85, 61)]:
                with self.assertRaises(cloud.Problem):
                    cloud.command(pair, "start", *vals)
            req.assert_not_called()
            cloud.command(pair, "start", 85, 15)
            req.assert_called_once_with(
                "/sessions/start",
                "a",
                body={"saunaId": 1, "temperature": 85, "timer": 15, "delay": 0},
            )
            cloud.command(pair, "stop")
            req.assert_called_with("/sessions/stop", "a", body={"saunaId": 1})
        with patch.object(cloud, "owner", return_value=2), patch.object(cloud, "request") as req:
            with self.assertRaises(cloud.Problem):
                cloud.command(pair, "start", 85, 15)
            req.assert_not_called()

    def test_refuse_stale_or_fault_or_busy(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch("time.time", return_value=T),
            patch.object(cloud, "command") as send,
        ):
            for r in [
                raw(T - 400, phase="idle"),
                raw(T, phase="idle", err="error"),
                raw(T),
                raw(T, start=T + 60),
            ]:
                with (
                    patch.object(cloud, "state", return_value=({}, r)),
                    self.assertRaises(cloud.Problem),
                ):
                    sauna.control(self.db, "start", 85, 15)
            send.assert_not_called()

    def test_refresh_and_retain_pinned_owner(self):
        pair = {"access": "a", "refresh": "r", "device": 4}
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(cloud, "load", return_value=pair),
            patch.object(cloud, "save") as save,
            patch.object(
                cloud,
                "request",
                side_effect=[
                    cloud.Expired(),
                    {"user": {"access_token": "b", "refresh_token": "s"}},
                    raw(T),
                ],
            ),
        ):
            self.assertEqual(cloud.state()[1], raw(T))
            save.assert_called_once_with({"access": "b", "refresh": "s", "device": 4})

    def test_first_live_shape(self):
        for t, temp in [(0, 6), (40, 6), (99, 6), (158, 10)]:
            self.add(t, temp=temp, duration=900)
        self.add(187, phase="idle", temp=10)
        self.assertEqual(self.queued(), ["start", "stop"])
        text = self.db.execute("select message from outbox where kind='stop'").fetchone()[0]
        self.assertIn("3m 07s", text)
        self.assertIn("5.3 cents", text)
        self.assertIn("0.37 kWh", text)
        row = self.db.execute("select peak_c,cost_cad from sessions").fetchone()
        self.assertEqual(row[0], 10)
        self.assertAlmostEqual(row[1], 0.052659)

    def test_muted(self):
        for t in (0, 120, 180, 840):
            monitor.observe(self.db, raw(T + t), T + t, "API", {"alerts_enabled": False})
        monitor.observe(
            self.db, raw(T + 900, phase="idle"), T + 900, "API", {"alerts_enabled": False}
        )
        self.assertEqual(self.queued(), [])
        self.assertIsNotNone(self.db.execute("select ended from sessions").fetchone()[0])

    def test_timed_out_control_no_replay(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(sauna, "publish"),
            patch("time.time", return_value=T),
            patch("time.sleep"),
            patch.object(cloud, "state", return_value=({}, raw(T - 1, phase="idle"))),
            patch.object(cloud, "command") as post,
        ):
            with self.assertRaisesRegex(cloud.Problem, "awaiting"):
                sauna.control(self.db, "start", 85, 15)
            with self.assertRaisesRegex(cloud.Problem, "already requested"):
                sauna.control(self.db, "start", 85, 15)
            post.assert_called_once()

    def test_confirmation_requires_matching_duration(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(sauna, "publish"),
            patch("time.time", return_value=T),
            patch("time.sleep"),
            patch.object(
                cloud,
                "state",
                side_effect=[({}, raw(T - 1, phase="idle"))] + [({}, raw(T, duration=1800))] * 7,
            ),
            patch.object(cloud, "command") as post,
        ):
            with self.assertRaisesRegex(cloud.Problem, "awaiting"):
                sauna.control(self.db, "start", 85, 15)
            post.assert_called_once()

    def test_stop_preempts_start_confirmation_and_late_start_cannot_overwrite_idle(self):
        seen = []

        def state():
            seen.append(1)
            if len(seen) == 1:
                return {}, raw(T - 10, phase="idle")
            if len(seen) == 2:
                # The On request has reached the cloud and its first read is in flight.
                # Verify a second process could dispatch Off without blocking.
                with (cloud.ROOT / "control.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = sauna.control(self.db, "stop")
                self.assertTrue(result["controller_confirmed"])
                return {}, raw(T + 1)
            return {}, raw(T + 2, phase="idle")

        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(cloud, "session", return_value={}),
            patch.object(cloud, "state", side_effect=state),
            patch.object(cloud, "command") as post,
            patch.object(sauna, "config", return_value={}),
            patch.object(sauna, "publish") as publish,
            patch("time.time", return_value=T),
            patch("time.sleep"),
        ):
            with self.assertRaisesRegex(cloud.Problem, "Superseded"):
                sauna.control(self.db, "start", 85, 60)
            self.assertEqual([c.args[1] for c in post.call_args_list], ["start", "stop"])
            self.assertEqual(publish.call_args.args[1]["phase"], "idle")
            self.assertEqual(monitor.get(self.db, "state")["phase"], "idle")

    def test_stop_checks_early_but_only_accepts_new_idle_after_a_temporary_error(self):
        with self.db:
            monitor.put(self.db, "state", {"reported": T})
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(cloud, "session", return_value={}),
            patch.object(
                cloud,
                "state",
                side_effect=[
                    ({}, raw(T, phase="idle")),
                    cloud.Problem("transient read error"),
                    ({}, raw(T + 1)),
                    ({}, raw(T + 2, phase="idle")),
                ],
            ) as read,
            patch.object(cloud, "command") as post,
            patch.object(sauna, "config", return_value={}),
            patch.object(sauna, "publish"),
            patch("time.time", return_value=T),
            patch("time.sleep") as sleep,
        ):
            self.assertTrue(sauna.control(self.db, "stop")["controller_confirmed"])
            self.assertEqual(read.call_count, 4)
            self.assertLess(sum(c.args[0] for c in sleep.call_args_list), 5)
            post.assert_called_once()

    def test_uncertain_stop_prevents_an_immediate_start(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(cloud, "session", return_value={}),
            patch.object(cloud, "state", return_value=({}, raw(T - 1, phase="idle"))),
            patch.object(cloud, "command") as post,
            patch("time.time", return_value=T),
            patch("time.sleep"),
        ):
            with self.assertRaisesRegex(cloud.Problem, "awaiting"):
                sauna.control(self.db, "stop")
            with self.assertRaisesRegex(cloud.Problem, "stop is still unconfirmed"):
                sauna.control(self.db, "start", 85, 60)
            post.assert_called_once()

    def test_stop_refreshes_preflight_only_and_never_replays_a_failed_post(self):
        pair = {"access": "original", "device": 1}
        renewed = {"access": "renewed", "device": 1}
        with (
            patch.object(cloud, "owner", side_effect=[cloud.Expired(), 1]) as owner,
            patch.object(cloud, "state", return_value=(renewed, {})) as refresh,
            patch.object(cloud, "request", side_effect=cloud.Expired()) as post,
        ):
            with self.assertRaises(cloud.Expired):
                cloud.command(pair, "stop")
            self.assertEqual(owner.call_count, 2)
            refresh.assert_called_once()
            post.assert_called_once_with("/sessions/stop", "renewed", body={"saunaId": 1})

    def test_delayed_homekit_start_reports_once_without_a_second_post(self):
        elapsed = 0.0

        def wait(delay):
            nonlocal elapsed
            elapsed += delay

        def state():
            if elapsed < 46:
                return {}, raw(T - 90, phase="idle")
            return {}, raw(T + 46, start=T + 45)

        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(cloud, "state", side_effect=state),
            patch.object(cloud, "command") as post,
            patch.object(sauna, "config", return_value={}),
            patch.object(sauna, "publish"),
            patch("time.time", side_effect=lambda: T + elapsed),
            patch("time.monotonic", side_effect=lambda: elapsed),
            patch("time.sleep", side_effect=wait),
        ):
            result = sauna.control(self.db, "start", 85, 60, homekit=True)
            self.assertTrue(result["controller_confirmed"])
            self.assertEqual(elapsed, 46)
            post.assert_called_once()

    def test_background_checks_are_bounded_under_network_delay(self):
        for action in ("start", "stop"):
            elapsed = 0.0
            with patch("time.monotonic", return_value=elapsed) as clock:
                for delay in sauna.confirmation_delays(action, True):
                    self.assertGreater(delay, 0)
                    self.assertLessEqual(delay, 2)
                    elapsed += delay
                    self.assertLessEqual(elapsed, 90)
                    elapsed += 0.17
                    clock.return_value = elapsed
            self.assertGreaterEqual(elapsed, 90)

    def test_rate_limit_ends_homekit_confirmation_without_replay(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(cloud, "session", return_value={}),
            patch.object(cloud, "command") as post,
            patch.object(cloud, "state", side_effect=cloud.Problem("HTTP 429")) as read,
            patch("time.sleep"),
            self.assertRaisesRegex(cloud.Problem, "awaiting"),
        ):
            sauna.control(self.db, "stop", homekit=True)
        post.assert_called_once()
        read.assert_called_once()

    def test_command_waits_for_new_controller_report(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.object(cloud, "ROOT", Path(home)),
            patch.object(sauna, "publish"),
            patch.object(sauna, "config", return_value={}),
            patch("time.time", return_value=T),
            patch("time.sleep"),
            patch.object(
                cloud,
                "state",
                side_effect=[
                    ({}, raw(T - 20, phase="idle")),
                    ({}, raw(T - 10, phase="idle")),
                    ({}, raw(T, duration=900)),
                ],
            ),
            patch.object(cloud, "command") as post,
        ):
            result = sauna.control(self.db, "start", 85, 15)
            self.assertTrue(result["controller_confirmed"])
            post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
