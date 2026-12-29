"""Offline regression for overlapping public-metadata refresh commands."""
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch


class RefreshCommandLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.script = self.directory / "scripts" / "refresh_updates.py"
        self.script.parent.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts" / self.script.name, self.script)
        self.state = {"sources": {}, "events": [], "checked_at": "fixture"}

    def invoke(self):
        with patch.object(sys, "path", sys.path.copy()), patch("builtins.print"):
            runpy.run_path(str(self.script), run_name="__main__")

    def test_overlap_is_refused_and_subsequent_run_succeeds(self):
        entered = []

        def collect(directory):
            entered.append(directory)
            if len(entered) == 1:
                with self.assertRaisesRegex(SystemExit, "Cannot lock"):
                    self.invoke()
            return self.state

        with patch("stealthprint.updates.refresh_monitor", side_effect=collect):
            self.invoke()
            self.invoke()
        self.assertEqual(entered, [self.directory / ".monitor-data"] * 2)

    def test_collector_failure_releases_lock(self):
        with patch("stealthprint.updates.refresh_monitor", side_effect=[ValueError("fixture"), self.state]):
            with self.assertRaisesRegex(ValueError, "fixture"):
                self.invoke()
            self.invoke()
