"""stealthprint match reports bad profile or library input with a short message, not a traceback."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PROFILE_CASES = {
    "malformed": b"{bad json",
    "missing": None,
    "non_utf8": b"\xff\xfe\xfa",
    "array": b"[]",
    "empty": b"",
    "null": b"null",
    "string": b'"just a string"',
}

LIBRARY_CASES = {
    "broken": b"broken",
    "non_utf8": b"\xff\xfe",
    "array": b"[]",
    "null": b"null",
}


def run_match(profile, library, *extra):
    env = dict(os.environ, PYTHONPATH=str(REPO), PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, "-c", "import sys; from stealthprint.cli import main; sys.exit(main())",
           "match", str(profile), "--library", str(library), *extra]
    return subprocess.run(cmd, cwd=REPO, env=env, text=True, capture_output=True, timeout=60)


class MatchBadInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        profiles = sorted((REPO / "fingerprints").glob("*.json"))
        self.assertGreaterEqual(len(profiles), 2)
        self.valid = profiles[0]
        self.library = self.tmp / "library"
        self.library.mkdir()
        for p in profiles[:2]:
            shutil.copy(p, self.library / p.name)
        self.empty_library = self.tmp / "empty"
        self.empty_library.mkdir()

    def assert_clean_failure(self, result):
        self.assertNotEqual(result.returncode, 0, result)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("Traceback", result.stdout)
        message = result.stderr.strip()
        self.assertTrue(message, result)
        self.assertEqual(len(message.splitlines()), 1, message)

    def test_valid_profile_still_matches(self):
        result = run_match(self.valid, self.library, "--json")
        self.assertIn(result.returncode, (0, 3, 4), result)
        self.assertNotIn("Traceback", result.stderr)
        json.loads(result.stdout)

    def test_bad_profiles(self):
        for name, content in PROFILE_CASES.items():
            profile = self.tmp / (name + ".json")
            if content is not None:
                profile.write_bytes(content)
            for label, library, extra in [
                ("text", self.library, ()),
                ("json", self.library, ("--json",)),
                ("empty library", self.empty_library, ("--json",)),
            ]:
                with self.subTest(case=name, mode=label):
                    result = run_match(profile, library, *extra)
                    self.assert_clean_failure(result)
                    self.assertIn("profile", result.stderr)

    def test_bad_library_files(self):
        for name, content in LIBRARY_CASES.items():
            library = self.tmp / ("lib_" + name)
            library.mkdir()
            for p in sorted((REPO / "fingerprints").glob("*.json"))[:2]:
                shutil.copy(p, library / p.name)
            (library / "zz_bad.json").write_bytes(content)
            for extra in [(), ("--json",)]:
                with self.subTest(case=name, json=bool(extra)):
                    result = run_match(self.valid, library, *extra)
                    self.assert_clean_failure(result)
                    self.assertIn("zz_bad.json", result.stderr)


if __name__ == "__main__":
    unittest.main()
