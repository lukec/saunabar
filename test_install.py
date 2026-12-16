"""Simulate login job replacement without running launchctl."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install


class Upgrade(unittest.TestCase):
    def test_transient_bootstrap_failure(self):
        results = [subprocess.CompletedProcess([], n) for n in (0, 5, 5, 0)]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(install, "AGENTS", Path(tmp)),
            patch.object(install.subprocess, "run", side_effect=results) as run,
            patch.object(install.time, "sleep"),
        ):
            install.service(install.MENU, ["example"])
        self.assertEqual(
            [c.args[0][1] for c in run.call_args_list],
            ["bootout", "bootstrap", "bootstrap", "bootstrap"],
        )

    def test_real_failure_stops(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(install, "AGENTS", Path(tmp)),
            patch.object(
                install.subprocess, "run", return_value=subprocess.CompletedProcess([], 13)
            ) as run,
            patch.object(install.time, "sleep"),
            self.assertRaises(SystemExit),
        ):
            install.service(install.MENU, ["example"])
        self.assertEqual(run.call_count, 2)
