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
        for n in [0, 60, 120, 180, 180, 240, 720]:
            self.add(n, temp=8 + n / 30)
        self.assertEqual(self.queued(), ["start"])
        self.add(780, temp=34)
        self.assertEqual(self.queued(), ["start", "eta"])
        self.add(1380, temp=80)
        self.assertEqual(self.queued(), ["start", "eta", "eta"])
        self.assertEqual(self.add(1440, temp=81)["eta"]["basis"], "measured")
        self.add(2100, temp=79)
        self.add(2400, phase="idle")
        self.add(2460, phase="idle")
        self.assertEqual(self.queued(), ["start", "eta", "eta", "stop"])
        row = self.db.execute("select message from outbox where kind='stop'").fetchone()
        self.assertIn("40m 00s", row[0])
        self.assertIn("CA$0.68", row[0])
        for r in self.db.execute("select message from outbox"):
            self.assertLessEqual(len(sms.prepare(r[0])), 155)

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
        self.add(0, temp=21)
        self.add(60, temp=23)
        s = self.add(120, temp=25)
        self.assertEqual(s["eta"]["at"], T + 1800)
        self.add(1800, temp=81)
        self.add(2000, phase="idle")
        self.assertEqual(self.add(2500, temp=21, start=T + 2500)["eta"]["basis"], "history")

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
        self.assertEqual(self.queued(), ["start", "stop", "start", "stop"])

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
