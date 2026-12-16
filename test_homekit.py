"""Offline tests for the last check between a Home request and the cloud."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cloud
from homekit import check, control


class DiscoveryTests(unittest.TestCase):
    def test_timing_report_contains_only_operation_and_elapsed_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertIsNone(check.timing("stop", path))
            (path / "last-stop.json").write_text(
                json.dumps(
                    {
                        "received": 100,
                        "accepted": 100.55,
                        "confirmed": 110.4,
                        "extra": "ignored",
                    }
                )
            )
            line = check.timing("stop", path)
            self.assertIn("confirmed +10.4s", line)
            self.assertNotIn("ignored", line)

    @patch.object(check.socket, "if_nameindex", return_value=[(1, "lo0"), (7, "en0")])
    def test_loopback_is_insufficient(self, _):
        self.assertFalse(check.visible(""))
        self.assertFalse(check.visible("Sauna (interface 1)"))
        self.assertTrue(check.visible("Sauna (interface 1)\nSauna (interface 7)"))


class HomeControlTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.issued = 5000.123
        self.health = {"paired": True, "online": True, "checked": 5000}
        self.write_health()
        (self.root / "allow-start").write_text("yes")
        (self.root / "request").write_text("5000123")
        clock = patch.object(control.time, "time", return_value=5001)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def write_health(self):
        (self.root / "health.json").write_text(json.dumps(self.health))

    def check_start(self):
        control.authorize(self.issued, self.root)

    def test_fresh_request_expires_and_cannot_come_from_future(self):
        self.check_start()
        for current in (5000, 5005.124, 5100):
            self.now.return_value = current
            with self.assertRaises(PermissionError):
                self.check_start()

    def test_needs_live_pairing(self):
        for key, value in (
            ("online", False),
            ("paired", False),
            ("checked", 4986),
            ("checked", 5002),
        ):
            with (
                self.subTest(key=key, value=value),
                patch.dict(self.health, {key: value}),
            ):
                self.write_health()
                with self.assertRaises(PermissionError):
                    self.check_start()

    def test_stop_cancels_authorization(self):
        (self.root / "request").unlink()
        with self.assertRaises(OSError):
            self.check_start()
        (self.root / "request").write_text("5000124")
        with self.assertRaises(PermissionError):
            self.check_start()

    def test_revocation_during_owner_check_prevents_post(self):
        self.check_start()

        def owner(_):
            (self.root / "allow-start").unlink()
            return "simulator"

        with (
            patch.object(cloud, "owner", owner),
            patch.object(cloud, "request") as post,
        ):
            with self.assertRaises(OSError):
                cloud.command(
                    {"access": None, "device": "simulator"},
                    "start",
                    85,
                    60,
                    before_start=self.check_start,
                )
            post.assert_not_called()

    def test_stop_does_not_require_start_permission(self):
        (self.root / "allow-start").unlink()
        with (
            patch.object(cloud, "owner", return_value="simulator"),
            patch.object(cloud, "request") as post,
        ):
            cloud.command(
                {"access": None, "device": "simulator"},
                "stop",
                before_start=self.check_start,
            )
            post.assert_called_once_with(
                "/sessions/stop", None, body={"saunaId": "simulator"}
            )
