"""Isolated tests. No real Keychain, Messages, Twilio, sauna or login jobs."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cloud
import monitor
import notifications as n
import sauna
import sms

PHONE = "+12025550123"  # Fictional NANP 555 number
SENDER = "+12025550124"
ADDRESS = "sauna@example.org"
KEYS = ("AC" + "1" * 32, "2" * 32, SENDER)


class Routing(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.root = Path(self.home.name)
        for module, field, value in (
            (cloud, "ROOT", self.root),
            (sauna, "SETTINGS", self.root / "settings.json"),
            (sauna, "SNAPSHOT", self.root / "status.json"),
            (sauna, "DB", self.root / "db"),
        ):
            obj = patch.object(module, field, value)
            obj.start()
            self.addCleanup(obj.stop)
        self.db = monitor.connect(sauna.DB)
        self.addCleanup(self.db.close)
        for module, field in (
            (cloud, "security"),
            (cloud, "request"),
            (sms, "call"),
            (n.subprocess, "run"),
        ):
            obj = patch.object(
                module, field, side_effect=AssertionError("Unexpected external action")
            )
            obj.start()
            self.addCleanup(obj.stop)

    def test_first_install_off_and_invalid_channel_off(self):
        for cfg in ({}, {"channel": "fake", "sms": True}, {"sms": False}):
            self.assertEqual(n.channel(cfg), "off")
            with self.assertRaises(cloud.Problem):
                n.send(cfg, n.TEST)

    def test_old_config_still_routes_to_twilio(self):
        legacy = {"phone": PHONE, "sms": True}
        with patch.object(sms, "send", return_value="delivered") as post:
            self.assertEqual(n.send(legacy, n.TEST), "delivered")
            post.assert_called_once_with(PHONE, n.TEST)

    def test_twilio_config_verified_and_secrets_omitted(self):
        fields = {"to": PHONE, "sid": KEYS[0], "token": KEYS[1], "sender": SENDER}
        entry = {"account_sid": KEYS[0], "phone_number": SENDER, "capabilities": {"sms": True}}
        with (
            patch.object(sms, "call", return_value={"incoming_phone_numbers": [entry]}),
            patch.object(cloud, "security", return_value=b"") as keychain,
            patch.object(sms, "load", return_value=KEYS),
        ):
            sauna.set_channel(self.db, "twilio", fields)
            self.assertEqual(keychain.call_args.args, ("-i",))
            self.assertIn("stdin", keychain.call_args.kwargs)
        self.assertEqual(sauna.config(), {"channel": "twilio", "phone": PHONE})
        sauna.publish(self.db, {})
        self.assertEqual(sauna.SETTINGS.stat().st_mode & 0o777, 0o600)
        for secret in [*KEYS, PHONE]:
            self.assertNotIn(secret, sauna.SNAPSHOT.read_text())

    def test_rejected_sender_preserves_selected_provider(self):
        sauna.set_channel(self.db, "imessage", {"to": ADDRESS})
        with (
            patch.object(sms, "call", return_value={"incoming_phone_numbers": []}),
            self.assertRaises(cloud.Problem),
        ):
            sauna.set_channel(
                self.db, "twilio", {"to": PHONE, "sid": KEYS[0], "token": KEYS[1], "sender": SENDER}
            )
        self.assertEqual(sauna.config(), {"channel": "imessage", "imessage_to": ADDRESS})

    def test_bad_addresses(self):
        for recipient in (
            "",
            "+1234",
            "abc\n@bad",
            "a@example.org\n",
            '"; do shell script "id"',
            "a b@example.org",
        ):
            with self.assertRaises(cloud.Problem):
                n.validate("imessage", recipient)
        with self.assertRaises(cloud.Problem):
            n.validate("twilio", ADDRESS)
        with self.assertRaises(cloud.Problem):
            n.updated({}, "twilio", {"to": PHONE, "token": "partial"})
        with patch.object(sms, "load", return_value=KEYS), self.assertRaises(cloud.Problem):
            n.updated({}, "twilio", {"to": SENDER})

    def test_power_is_local_and_keeps_delivery_settings(self):
        settings = {"channel": "twilio", "rate": 0.25, "phone": PHONE}
        sauna.write_json(sauna.SETTINGS, settings)
        sauna.write_json(sauna.SNAPSHOT, {"checked": 123, "valid": False})
        self.assertIn("9 kW", sauna.power_setting(self.db))
        self.assertIn("7.5 kW", sauna.power_setting(self.db, "7.5"))
        self.assertEqual(sauna.sampling_settings()["heater_kw"], 7.5)
        updated = json.loads(sauna.SNAPSHOT.read_text())
        self.assertEqual((updated["heater_kw"], updated["checked"]), (7.5, 123))
        for bad in ["nan", "inf", "9000", "0", "-1", "invalid"]:
            with self.assertRaises(cloud.Problem):
                sauna.power_setting(self.db, bad)
        self.assertIn("9 kW", sauna.power_setting(self.db, "default"))
        self.assertEqual(sauna.config(), settings)

    def test_switch_preserves_preferences_and_cancels_queued_delivery(self):
        sauna.write_json(
            sauna.SETTINGS, {"sms": True, "phone": PHONE, "rate": 0.25, "time_of_day": True}
        )
        monitor.queue(self.db, 1, "start", 2, "SAUNA ON · Test")
        sauna.set_channel(self.db, "imessage", {"to": ADDRESS})
        self.assertEqual(self.db.execute("select status from outbox").fetchone()[0], "muted")
        self.assertEqual(n.destination(sauna.config(), "imessage"), ADDRESS)
        sauna.set_channel(self.db, "off", {})
        with patch.object(sms, "load", return_value=KEYS):
            sauna.set_channel(self.db, "twilio", {})
        self.assertEqual(
            sauna.config(),
            {
                "channel": "twilio",
                "phone": PHONE,
                "rate": 0.25,
                "time_of_day": True,
                "imessage_to": ADDRESS,
            },
        )

    def test_messages_transport_only_receives_stdin(self):
        paths = []

        def local(argv, **kwargs):
            self.assertNotIn(ADDRESS, " ".join(argv))
            self.assertNotIn(n.TEST, " ".join(argv))
            path = Path(argv[argv.index("--stdin") + 1])
            paths.append(path)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(json.loads(path.read_text()), {"to": ADDRESS, "text": n.TEST})
            Path(argv[argv.index("--stdout") + 1]).write_text("submitted\n")

        with patch.object(n.subprocess, "run", side_effect=local):
            self.assertEqual(
                n.send({"channel": "imessage", "imessage_to": ADDRESS}, n.TEST), "submitted"
            )
        self.assertFalse(paths[0].exists())

    def test_message_timeout_never_falls_back_or_replays(self):
        sauna.set_channel(self.db, "imessage", {"to": ADDRESS})
        monitor.queue(self.db, 1, "start", 100, "SAUNA ON · Test")
        with (
            patch("time.time", return_value=110),
            patch.object(
                n.subprocess, "run", side_effect=subprocess.TimeoutExpired("open", 75)
            ) as launch,
            patch.object(sms, "send") as text,
        ):
            sauna.deliver(self.db)
            sauna.deliver(self.db)
            launch.assert_called_once()
            text.assert_not_called()
        self.assertEqual(self.db.execute("select status from outbox").fetchone()[0], "uncertain")

    def test_environment_only_on_explicit_import(self):
        env = dict(zip(sms.NAMES, KEYS), SAUNABAR_TO=PHONE)
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(n.channel(sauna.config()), "off")
            self.assertEqual(
                n.prompt({}, "twilio", True),
                {"to": PHONE, "sid": KEYS[0], "token": KEYS[1], "sender": SENDER},
            )

    def test_reject_free_form_messages(self):
        with self.assertRaises(cloud.Problem):
            n.send({"channel": "imessage", "imessage_to": ADDRESS}, "other text")
        self.assertTrue(sms.prepare(n.TEST).startswith("SAUNA TEST -"))

    def test_ready_message_on_both_channels(self):
        message = "SAUNA READY · 82°C at 2:15 PM · 52m 07s from start."
        with (
            patch.object(n, "imessage", return_value="submitted") as apple,
            patch.object(sms, "send", return_value="delivered") as twilio,
        ):
            n.send({"channel": "imessage", "imessage_to": ADDRESS}, message)
            apple.assert_called_once_with(ADDRESS, message)
            n.send({"channel": "twilio", "phone": PHONE}, message)
            twilio.assert_called_once_with(PHONE, message)
            self.assertLessEqual(len(sms.prepare(message)), 155)

    def test_messages_as_a_session_channel(self):
        sauna.set_channel(self.db, "imessage", {"to": ADDRESS})
        self.assertTrue(sauna.sampling_settings()["alerts_enabled"])
        self.assertNotIn("imessage_to", sauna.sampling_settings())
        monitor.queue(self.db, 1, "eta", 100, "SAUNA HEATING · 55°C")
        with (
            patch("time.time", return_value=110),
            patch.object(n, "imessage", return_value="submitted") as send,
        ):
            sauna.deliver(self.db)
            send.assert_called_once_with(ADDRESS, "SAUNA HEATING · 55°C")
        self.assertEqual(monitor.get(self.db, "receipt"), "submitted")


if __name__ == "__main__":
    unittest.main()
