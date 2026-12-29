"""Publishing a fresh state must not consume unrelated neighboring files."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from stealthprint.updates import refresh_monitor


class StateOutputTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "state.json"
        self.other = self.root / "state.json.tmp"

    def test_preserves_preexisting_neighbor(self):
        self.other.write_bytes(b"unfinished work")
        state = refresh_monitor(self.root, sources=())
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), state)
        self.assertEqual(self.other.read_bytes(), b"unfinished work")
        self.assertEqual(set(self.root.iterdir()), {self.output, self.other})

    def test_neighbor_directory_does_not_block_publication(self):
        self.other.mkdir()
        state = refresh_monitor(self.root, sources=())
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), state)
        self.assertTrue(self.other.is_dir())

    def test_failed_replace_keeps_previous_state_and_neighbor(self):
        refresh_monitor(self.root, sources=())
        previous = self.output.read_bytes()
        self.other.write_bytes(b"keep")
        with patch.object(Path, "replace", side_effect=OSError("unavailable")):
            with self.assertRaisesRegex(OSError, "unavailable"):
                refresh_monitor(self.root, sources=())
        self.assertEqual(self.output.read_bytes(), previous)
        self.assertEqual(self.other.read_bytes(), b"keep")
        self.assertEqual(set(self.root.iterdir()), {self.output, self.other})

    def test_exclusive_creation_retries_an_occupied_name(self):
        first, second = UUID(int=1), UUID(int=2)
        occupied = self.root / ("state.json." + first.hex + ".tmp")
        occupied.write_bytes(b"keep")
        with patch("stealthprint.updates.uuid.uuid4", side_effect=[first, second]) as names:
            refresh_monitor(self.root, sources=())
        self.assertEqual(names.call_count, 2)
        self.assertEqual(occupied.read_bytes(), b"keep")
        self.assertEqual(set(self.root.iterdir()), {self.output, occupied})
