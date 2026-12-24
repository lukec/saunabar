"""Offline visit grouping across timer expiries and quick manual restarts."""

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import monitor
import sauna
import sms
from test_saunabar import T, raw


class VisitTests(unittest.TestCase):
    def setUp(self):
        self.db = monitor.connect(":memory:")
        self.addCleanup(self.db.close)

    def on(self, start, elapsed, temp, *, target=85, power=9.0, rate=0.14, duration=3600):
        stamp = T + start + elapsed
        with self.db:
            monitor.observe(
                self.db,
                raw(stamp, start=T + start, temp=temp, target=target, duration=duration),
                stamp,
                "API",
                {"alerts_enabled": True, "heater_kw": power, "rate": rate},
            )

    def idle(self, t):
        with self.db:
            monitor.observe(
                self.db, raw(T + t, phase="idle"), T + t, "API", {"alerts_enabled": True}
            )

    def messages(self, kind):
        return [
            r[0]
            for r in self.db.execute(
                "SELECT message FROM outbox WHERE kind=? AND status IN ('pending','sent') ORDER BY id",
                (kind,),
            )
        ]

    def delivered(self):
        self.db.execute("UPDATE outbox SET status='sent' WHERE status='pending'")

    def test_timer_restart_groups_existing_records_without_charging_for_gap(self):
        self.on(0, 0, 2)
        self.on(0, 180, 6)
        self.on(0, 3240, 82)
        self.delivered()
        self.idle(3610)  # First idle report lags the timer.
        self.assertEqual(len(self.messages("stop")), 1)
        self.delivered()
        self.on(3677, 0, 82, power=7.5, rate=0.2)
        self.on(3677, 180, 82, power=7.5, rate=0.2)
        self.assertEqual(monitor.visit_history(self.db, 5, completed_only=True), [])
        live = monitor.visit_history(self.db, 1)[0]
        self.assertIsNone(live["ended"])
        self.assertEqual(live["runtime_seconds"], 3780)
        self.assertTrue(self.messages("start")[-1].startswith("SAUNA ON · Resumed"))
        self.on(3677, 240, 78)
        self.on(3677, 600, 86)
        self.idle(3677 + 900)
        self.assertEqual(len(self.messages("ready")), 1)
        (visit,) = monitor.visit_history(self.db, 5, completed_only=True)
        self.assertEqual(visit["run_count"], 2)
        self.assertEqual(visit["hot_at"], T + 3240)
        self.assertEqual(visit["initial_c"], 2)
        self.assertEqual(visit["peak_c"], 86)
        self.assertEqual(visit["pause_seconds"], 77)
        self.assertEqual(visit["runtime_seconds"], 4500)
        self.assertAlmostEqual(visit["kwh"], 7.2 + 1.5)
        self.assertAlmostEqual(visit["cost_cad"], 7.2 * 0.14 + 1.5 * 0.20)
        self.assertEqual(self.db.execute("SELECT count(*) FROM sessions").fetchone()[0], 2)
        final = self.messages("stop")[-1]
        self.assertIn("75m 00s total across 2 runs", final)
        self.assertIn("~8.70 kWh", final)
        self.assertIn("~CA$1.31", final)
        self.assertLessEqual(len(sms.prepare(final)), 155)

    def test_cold_timer_alert_is_immediate_then_one_ready_for_the_whole_visit(self):
        self.on(0, 0, 6)
        self.on(0, 3540, 74)
        self.idle(3610)
        stop = self.db.execute("SELECT * FROM outbox WHERE kind='stop'").fetchone()
        self.assertEqual(stop["due"], T + 3610)
        self.assertIn("Timer ended below 80°C", stop["message"])
        self.assertIn("74°C", stop["message"])
        self.delivered()
        self.on(3690, 0, 74)
        self.on(3690, 180, 78)
        self.on(3690, 360, 82)
        self.on(3690, 420, 82)
        (ready,) = self.messages("ready")
        self.assertIn("67m 30s from visit start", ready)
        self.idle(4290)
        self.assertIn("70m 00s total across 2 runs", self.messages("stop")[-1])

    def test_lower_target_does_not_trigger_warmup_warning(self):
        self.on(0, 180, 54, target=65, duration=900)
        self.idle(900)
        self.assertNotIn("below 80", self.messages("stop")[0])

    def test_timer_changes_at_ready_preserve_one_alert_and_one_training_curve(self):
        self.on(0, 0, 34)
        self.on(0, 180, 38)
        self.on(0, 1500, 78)
        self.delivered()
        # The first hot report also changed the start time. A second
        # timer correction arrived before the delivery job ran.
        self.on(1800, 0, 82)
        (ready,) = self.messages("ready")
        self.assertIn("30m 00s from visit start", ready)
        self.on(1801, 20, 82)
        self.assertEqual(self.messages("ready"), [ready])
        self.assertEqual(len(self.messages("start")), 1)
        self.assertEqual(self.messages("stop"), [])
        self.delivered()
        self.on(1801, 300, 82)
        self.assertEqual(self.messages("ready"), [ready])
        self.idle(2400)
        self.assertEqual(monitor.visit_history(self.db, 1)[0]["run_count"], 3)
        self.on(4000, 0, 34)
        eta = monitor.get(self.db, "state")["eta"]
        self.assertEqual(eta["basis"], "history")
        self.assertEqual(eta["at"], T + 4000 + 1800)

    def test_timer_change_keeps_live_trend_and_uses_new_deadline(self):
        for t in range(0, 901, 60):
            self.on(0, t, 21 + t / 30, duration=1200)
        before = monitor.get(self.db, "state")["eta"]
        self.assertIn("past the timer", before["text"])
        self.on(960, 0, 53)
        after = monitor.get(self.db, "state")["eta"]
        self.assertEqual(after["basis"], "curve")
        self.assertEqual(before["at"], after["at"])
        self.assertNotIn("past the timer", after["text"])

    def test_short_unannounced_visit_stays_silent_across_timer_change(self):
        self.on(0, 0, 78)
        self.on(60, 0, 82)
        self.on(60, 60, 82)
        self.idle(120)
        self.assertEqual(self.db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)

    def test_exact_gap_is_inclusive_chains_and_resets_after_limit(self):
        for start in [0, 900, 1800, 2701]:
            self.on(start, 180, 34)
            self.delivered()
            self.idle(start + 600)
            self.delivered()
        latest, previous = monitor.visit_history(self.db, 30)
        self.assertEqual(latest["run_count"], 1)
        self.assertEqual(previous["run_count"], 3)
        self.assertEqual(previous["runtime_seconds"], 1800)
        self.assertEqual(previous["pause_seconds"], 600)
        self.assertIn("Started", self.messages("start")[-1])
        self.assertEqual(monitor.visit_history(self.db, 1), [latest])

    def test_cli_and_snapshot_agree_and_raw_runs_remain_available(self):
        self.on(0, 180, 42)
        self.idle(600)
        self.on(660, 180, 70)
        self.idle(1260)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with sqlite3.connect(path / "test.db") as copy:
                self.db.backup(copy)

            def history(*args):
                buf = io.StringIO()
                with (
                    patch("sys.argv", ["sauna", "history", *args]),
                    contextlib.redirect_stdout(buf),
                ):
                    self.assertEqual(sauna.main(), 0)
                return json.loads(buf.getvalue())

            with (
                patch.object(sauna, "ROOT", path),
                patch.object(sauna, "DB", path / "test.db"),
                patch.object(sauna, "SNAPSHOT", path / "state.json"),
                patch.object(sauna, "config", return_value={}),
            ):
                visits = history()
                self.assertEqual(len(visits), 1)
                self.assertEqual(len(history("--runs")), 2)
                state = sauna.publish(self.db, monitor.get(self.db, "state"))
                self.assertEqual(visits, state["history"])


if __name__ == "__main__":
    unittest.main()
