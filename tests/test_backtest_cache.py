"""Drive the catalog backtest CLI with synthetic archive responses only."""
import contextlib
import gzip
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backtest_catalog.py"
FIRST, SECOND = "20250101000000", "20250102000000"
VALID = json.dumps({"data": [{"id": "fixture/model"}]}).encode()


class CatalogCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        (self.root / "reveals.json").write_text('{"reveals": []}')
        (self.root / "chronicle.json").write_text('[]')

    def run_backtest(self, responses):
        requested = []

        def open_fixture(request, **_):
            url = request.full_url
            if "/cdx/search/cdx?" in url:
                return io.BytesIO(json.dumps([["timestamp"], [FIRST], [SECOND]]).encode())
            stamp = url.split("/web/")[1].split("id_/")[0]
            requested.append(stamp)
            return io.BytesIO(responses[stamp])

        out = self.root / "report.json"
        argv = [str(SCRIPT), "--cache", str(self.cache), "--reveals", str(self.root / "reveals.json"),
                "--chronicle", str(self.root / "chronicle.json"), "--out", str(out)]
        with patch.object(sys, "argv", argv), patch("urllib.request.urlopen", side_effect=open_fixture), \
             patch("time.sleep"), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        return json.loads(out.read_text()), requested

    def test_invalid_download_does_not_poison_future_runs(self):
        report, requests = self.run_backtest({FIRST: VALID, SECOND: b"<html>temporarily unavailable</html>"})
        self.assertEqual(requests, [FIRST, SECOND])
        self.assertEqual(report["window"], [FIRST, FIRST])
        self.assertFalse((self.cache / (SECOND + ".json")).exists())

        # An empty but valid catalog is still a successfully observed day.
        report, requests = self.run_backtest({SECOND: b'{"data": []}'})
        self.assertEqual(requests, [SECOND])
        self.assertEqual((report["window"], report["snapshots"]), ([FIRST, SECOND], 2))
        self.assertEqual(self.run_backtest({})[1], [])

    def test_named_leads_keep_preview_and_final_releases_separate(self):
        def catalog(*ids):
            return json.dumps({"data": [{"id": model_id} for model_id in ids]}).encode()

        models = [
            {"id": name, "name": name, "dates": {"announced": "2025-01-03"}}
            for name in ("comet", "comet-preview", "moon", "plain")
        ]
        (self.root / "chronicle.json").write_text(json.dumps(models))
        report, _ = self.run_backtest({
            FIRST: catalog("fixture/comet-preview", "fixture/moon-preview", "fixture/plain-it"),
            SECOND: catalog("fixture/comet"),
        })
        matches = {row["chronicle"]: (row["catalog"], row["first_seen"], row["lead_days"])
                   for row in report["named"]}
        self.assertEqual(matches, {
            "comet": ("fixture/comet", "2025-01-02", 1),
            "comet-preview": ("fixture/comet-preview", "2025-01-01", 2),
            "plain": ("fixture/plain-it", "2025-01-01", 2),
        })
        self.assertEqual(report["named_summary"]["matched"], 3)

    def test_no_usable_days_leaves_report_unchanged(self):
        out = self.root / "report.json"
        out.write_text("previous report")
        with self.assertRaises(SystemExit) as failure:
            self.run_backtest({FIRST: b"unavailable", SECOND: b'{"data": {}}'})
        self.assertEqual(failure.exception.code, 2)
        self.assertEqual(out.read_text(), "previous report")
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_repairs_existing_bad_caches_and_reuses_valid_gzip(self):
        for corrupt in (b"{", b"[]", b'{"data": {}}', b'{"data": [{}]}', gzip.compress(VALID)[:-3]):
            with self.subTest(corrupt=corrupt):
                (self.cache / (FIRST + ".json")).write_bytes(gzip.compress(VALID))
                bad = self.cache / (SECOND + ".json")
                bad.write_bytes(corrupt)
                report, requests = self.run_backtest({SECOND: VALID})
                self.assertEqual(requests, [SECOND])
                self.assertEqual((report["snapshots"], report["catalog_ids"]), (2, 1))
                self.assertEqual(bad.read_bytes(), VALID)
                self.assertEqual(self.run_backtest({})[1], [])
