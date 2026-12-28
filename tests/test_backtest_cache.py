"""Drive the catalog backtest CLI with synthetic archive responses only."""
import contextlib
import errno
import gzip
import io
import json
from pathlib import Path
import os
import runpy
import stat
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

    def run_backtest(self, responses, stamps=(FIRST, SECOND)):
        requested = []

        def open_fixture(request, **_):
            url = request.full_url
            if "/cdx/search/cdx?" in url:
                return io.BytesIO(json.dumps([["timestamp"]] + [[stamp] for stamp in stamps]).encode())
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

    def test_incomplete_catalog_pages_are_retried(self):
        third = "20250103000000"
        stamps = (FIRST, SECOND, third)
        row = {"id": "fixture/partial"}
        complete = b'{"data":[],"total_count":0,"links":{"next":null}}'
        report, requests = self.run_backtest({
            FIRST: complete,
            SECOND: json.dumps({"data": [row], "links": {"next": "?page=2"}}).encode(),
            third: json.dumps({"data": [row], "total_count": 2}).encode(),
        }, stamps=stamps)
        self.assertEqual(requests, list(stamps))
        self.assertEqual((report["snapshots"], report["catalog_ids"]), (1, 0))
        self.assertEqual(report["archive_coverage"]["unavailable_timestamps"], [SECOND, third])
        repaired, requests = self.run_backtest({SECOND: VALID, third: complete}, stamps=stamps)
        self.assertEqual(requests, [SECOND, third])
        self.assertEqual((repaired["snapshots"], repaired["catalog_ids"]), (3, 1))
        self.assertEqual(repaired["archive_coverage"]["unavailable_timestamps"], [])
        self.assertEqual(self.run_backtest({}, stamps=stamps)[1], [])

    def test_report_distinguishes_an_unusable_snapshot_from_an_unlisted_day(self):
        third = "20250103000000"
        empty = b'{"data": []}'
        complete, _ = self.run_backtest({FIRST: VALID, third: empty}, stamps=(FIRST, third))
        partial, requests = self.run_backtest({SECOND: b"<html>error</html>"},
                                              stamps=(FIRST, SECOND, third))
        self.assertEqual(requests, [SECOND])  # The two usable endpoints were cached.
        self.assertEqual(complete["window"], partial["window"])
        self.assertEqual((complete["snapshots"], partial["snapshots"]), (2, 2))
        self.assertNotEqual(complete, partial)
        self.assertEqual(complete["archive_coverage"],
                         {"listed_snapshots": 2, "unavailable_timestamps": []})
        self.assertEqual(partial["archive_coverage"],
                         {"listed_snapshots": 3, "unavailable_timestamps": [SECOND]})

        repaired, requests = self.run_backtest({SECOND: empty}, stamps=(FIRST, SECOND, third))
        self.assertEqual(requests, [SECOND])
        self.assertEqual(repaired["snapshots"], 3)
        self.assertEqual(repaired["archive_coverage"],
                         {"listed_snapshots": 3, "unavailable_timestamps": []})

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

    def test_named_leads_preserve_unicode_names_and_reject_empty_keys(self):
        names = ("海月-2", "深海-2", "!!!", "cafe\u0301-3", "कल-4", "काल-4")
        models = [{"id": name, "name": name, "dates": {"announced": "2025-01-03"}}
                  for name in names]
        (self.root / "chronicle.json").write_text(json.dumps(models))

        def catalog(*slugs):
            return json.dumps({"data": [{"id": "fixture/" + slug} for slug in slugs]}).encode()

        report, _ = self.run_backtest({
            FIRST: catalog("春风-2", "---", "café-3", "कल-4"),
            SECOND: catalog("海月-2", "काल-4"),
        })
        self.assertEqual([(row["chronicle"], row["catalog"], row["lead_days"])
                          for row in report["named"]], [
            ("海月-2", "fixture/海月-2", 1), ("cafe\u0301-3", "fixture/café-3", 2),
            ("कल-4", "fixture/कल-4", 2), ("काल-4", "fixture/काल-4", 1),
        ])

    def test_named_leads_keep_numeric_version_boundaries(self):
        models = [{"id": model, "name": model, "dates": {"announced": "2025-01-03"}}
                  for model in ("orbit-2-10", "orbit-21-0", "orbit-210")]
        (self.root / "chronicle.json").write_text(json.dumps(models))
        report, _ = self.run_backtest({
            FIRST: b'{"data":[{"id":"fixture/orbit-2.10-instruct"}]}',
            SECOND: b'{"data":[{"id":"fixture/orbit-21.0:free"}]}',
        })
        self.assertEqual([(r["chronicle"], r["catalog"], r["lead_days"]) for r in report["named"]], [
            ("orbit-2-10", "fixture/orbit-2.10-instruct", 2),
            ("orbit-21-0", "fixture/orbit-21.0:free", 1),
        ])

    def test_different_archive_observations_remain_visible_when_first_seen_ties(self):
        third = "20250103000000"
        names = ("observed", "backdated")
        models = [{"id": name, "name": name, "dates": {"announced": "2025-01-02"}}
                  for name in names]
        reveals = [{"stealth": "fixture/" + name, "release": "2025-01-02",
                    "status": "confirmed", "chronicle": name, "revealed": name}
                   for name in (*names, "absent")]
        (self.root / "chronicle.json").write_text(json.dumps(models))
        (self.root / "reveals.json").write_text(json.dumps({"reveals": reveals}))
        report, _ = self.run_backtest({
            FIRST: b'{"data": [{"id": "fixture/observed"}]}',
            third: b'{"data": [{"id": "fixture/observed"},'
                   b'{"id": "fixture/backdated", "created": 1735689600}]}',
        }, stamps=(FIRST, third))

        for collection, key in (("named", "catalog"), ("stealth", "stealth")):
            rows = {row[key]: row for row in report[collection]}
            for name, archived in zip(names, ("2025-01-01", "2025-01-03")):
                with self.subTest(collection=collection, name=name):
                    row = rows["fixture/" + name]
                    self.assertEqual((row["first_seen"], row["lead_days"]), ("2025-01-01", 1))
                    self.assertEqual(row["first_archived"], archived)
        missing = next(row for row in report["stealth"] if row["stealth"] == "fixture/absent")
        self.assertIsNone(missing["first_archived"])

    def test_bad_optional_created_dates_keep_the_observed_snapshot_day(self):
        ids = ("boolean", "out-of-range", "before-range", "dated", "revised", "epoch")
        models = [{"id": name, "name": name, "dates": {"announced": "2025-01-03"}}
                  for name in ids]
        (self.root / "chronicle.json").write_text(json.dumps(models))

        def catalog(entries):
            return json.dumps({"data": [{"id": "fixture/" + name, "created": value}
                                        for name, value in entries]}).encode()

        report, _ = self.run_backtest({
            FIRST: catalog([("revised", 1735603200)]),  # 2024-12-31 UTC
            SECOND: catalog(zip(ids, (True, 10**60, -(10**60), 1735689600.5, False, 0))),
        })
        self.assertEqual({row["chronicle"]: row["first_seen"] for row in report["named"]}, {
            "boolean": "2025-01-02", "out-of-range": "2025-01-02", "before-range": "2025-01-02",
            "dated": "2025-01-01", "revised": "2024-12-31", "epoch": "1970-01-01",
        })
        self.assertEqual(report["snapshots"], 2)
        self.assertEqual(self.run_backtest({})[1], [])  # Usable archives stay reusable.

    def test_failed_report_write_keeps_last_complete_report(self):
        out = self.root / "report.json"
        previous = b'{"previous":"complete"}'
        out.write_bytes(previous)
        original_open = open

        @contextlib.contextmanager
        def partial_write_then_fail(stream):
            with stream:
                write = stream.write

                def fail(text):
                    write(text[:8])
                    stream.flush()
                    raise OSError(errno.ENOSPC, "synthetic disk full")

                with patch.object(stream, "write", side_effect=fail):
                    yield stream

        def open_fixture(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            return partial_write_then_fail(stream) if mode == "w" else stream

        original_files = set(self.root.iterdir())
        with patch("builtins.open", side_effect=open_fixture), self.assertRaises(OSError) as error:
            self.run_backtest({FIRST: VALID, SECOND: VALID})
        self.assertEqual(error.exception.errno, errno.ENOSPC)
        self.assertEqual(out.read_bytes(), previous)
        self.assertEqual(set(self.root.iterdir()), original_files)
        report, requests = self.run_backtest({})
        self.assertEqual((report["snapshots"], requests), (2, []))

    @unittest.skipUnless(os.name == "posix", "POSIX symlink, modes and hard links")
    def test_report_update_preserves_output_links_and_permissions(self):
        out = self.root / "report.json"
        target = self.root / "actual.json"
        target.write_text("previous")
        target.chmod(0o640)
        out.symlink_to(target.name)
        report, _ = self.run_backtest({FIRST: VALID, SECOND: VALID})
        self.assertTrue(out.is_symlink())
        self.assertEqual(json.loads(target.read_text()), report)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        other = self.root / "alias.json"
        os.link(target, other)
        target.write_text("previous")
        report, _ = self.run_backtest({})
        self.assertTrue(target.samefile(other))
        self.assertEqual(json.loads(other.read_text()), report)

    def test_invalid_chronicle_never_replaces_a_previous_report(self):
        chronicle = self.root / "chronicle.json"
        out = self.root / "report.json"
        for payload in ({"error": "temporarily unavailable"}, {"models": {}}, {"models": ""},
                        {"models": None}, None, ""):
            with self.subTest(payload=payload):
                chronicle.write_text(json.dumps(payload))
                out.write_text("previous report")
                with self.assertRaises(SystemExit) as failure:
                    self.run_backtest({FIRST: VALID, SECOND: VALID})
                self.assertEqual(failure.exception.code, 2)
                self.assertEqual(out.read_text(), "previous report")

    def test_empty_and_populated_chronicle_collections_remain_valid(self):
        model = {"id": "model", "name": "Model", "dates": {"announced": "2025-01-03"}}
        for rows in ([], [model]):
            for payload in (rows, {"models": rows}):
                with self.subTest(payload=payload):
                    (self.root / "chronicle.json").write_text(json.dumps(payload))
                    report, _ = self.run_backtest({FIRST: VALID, SECOND: VALID})
                    self.assertEqual(report["named_summary"]["matched"], len(rows))
                    self.assertEqual([r["chronicle"] for r in report["named"]],
                                     [r["id"] for r in rows])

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
