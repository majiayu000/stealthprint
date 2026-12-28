"""Blind-evaluation scoring on synthetic survey rows; no network."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch

_spec = importlib.util.spec_from_file_location(
    "blind_eval", os.path.join(os.path.dirname(__file__), "..", "scripts", "blind_eval.py"))
blind_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(blind_eval)

TRUTH = {"equivalent": [["qwen3", "mimo-v2.5"]],
         "models": {"q": "mimo-v2.5", "d": "deepseek", "w": "glm5", "c": None, "g": None, "m": "llama3"}}


def row(model, best, exact, n=10, complete=True):
    return {"model": model, "complete": complete, "best": best, "scores": {best: {"exact": exact, "n": n}}}


class BlindEvalTests(unittest.TestCase):
    def test_outcomes(self):
        rows = [row("q", "qwen3", 10), row("d", "deepseek", 10), row("w", "llama3", 9),
                row("c", "o200k_base", 3), row("g", "o200k_base", 10), row("m", "llama3", 5)]
        result = blind_eval.score_rows(rows, TRUTH)
        outcomes = {r["model"]: r["outcome"] for r in result["rows"]}
        self.assertEqual(outcomes, {"q": "correct", "d": "correct", "w": "wrong",
                                    "c": "correct_reject", "g": "false_positive", "m": "miss"})
        self.assertEqual(result["positive_accuracy"], 0.5)
        self.assertEqual(result["negative_reject_rate"], 0.5)
        self.assertEqual(result["precision_by_tier"]["high"], {"n": 3, "precision": 0.667})
        self.assertEqual(result["precision_by_tier"]["medium"], {"n": 1, "precision": 0.0})

    def test_missing_vendor_metadata_is_not_an_attribution(self):
        truth = {
            "equivalent": [["a", "b"], ["x", "y", "z"]],
            "candidate_vendor": {"a": "first", "x": "first", "y": "second"},
            "models": {m: {"vocab": m, "vendor": "first"} for m in ("solo", "a", "x")},
        }
        result = blind_eval.score_rows([row(m, m, 10) for m in truth["models"]], truth)
        self.assertEqual([r["vendor"] for r in result["rows"]], [None, None, "ambiguous"])
        self.assertEqual(result["vendor_attribution"], {"correct": 0, "ambiguous": 1, "wrong": 0})
        self.assertEqual(result["positive_accuracy"], 1.0)

    def test_vendor_attribution_separates_shared_vocabularies(self):
        truth = {"equivalent": [["qwen3", "mimo-v2.5"]],
                 "candidate_vendor": {"qwen3": "qwen", "mimo-v2.5": "xiaomi", "deepseek": "deepseek"},
                 "models": {"step": {"vocab": "deepseek", "vendor": "stepfun"},
                            "ds": {"vocab": "deepseek", "vendor": "deepseek"},
                            "mimo": {"vocab": "mimo-v2.5", "vendor": "xiaomi"}}}
        rows = [row("step", "deepseek", 10), row("ds", "deepseek", 10), row("mimo", "qwen3", 10)]
        result = blind_eval.score_rows(rows, truth)
        vendor = {r["model"]: (r["outcome"], r["vendor"]) for r in result["rows"]}
        self.assertEqual(vendor, {"step": ("correct", "wrong"), "ds": ("correct", "correct"),
                                  "mimo": ("correct", "ambiguous")})
        self.assertEqual(result["vendor_attribution"], {"correct": 1, "ambiguous": 1, "wrong": 1})

    def test_nonpositive_deltas_are_invalid_not_misses(self):
        bad = row("d", "deepseek", 3)
        bad["deltas"] = {"p1": 4, "p2": -2}
        result = blind_eval.score_rows([bad], TRUTH)
        self.assertEqual(result["invalid"], {"d": "nonpositive_delta"})
        self.assertEqual(result["graded"], 0)
        self.assertNotIn("d", result["missing"])

    def test_incomplete_and_unknown_rows_are_not_graded(self):
        result = blind_eval.score_rows([row("q", "qwen3", 10, complete=False), row("zzz", "qwen3", 10)], TRUTH)
        self.assertEqual(result["graded"], 0)
        self.assertIn("q", result["missing"])

    def test_observed_verdict_requires_complete_valid_measurements(self):
        rows = [row("partial", "demo", 1, n=1, complete=False),
                row("flat", "demo", 9), row("reversed", "demo", 9),
                row("valid", "demo", 10)]
        for item, final in zip(rows, [2, 0, -1, 2]):
            n = item["scores"]["demo"]["n"]
            item["deltas"] = {str(i): 2 if i < n - 1 else final for i in range(n)}
            item["base_api"] = 7
            item["class"] = None
        inputs = {"truth.json": json.dumps({"models": {}, "observe": [r["model"] for r in rows]}),
                  "rows.jsonl": "\n".join(map(json.dumps, rows))}
        stdout = StringIO()
        with patch("builtins.open", side_effect=lambda path, **kw: StringIO(inputs[path])), redirect_stdout(stdout):
            blind_eval.main(["score", "rows.jsonl", "--truth", "truth.json"])
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["graded"], 0)
        for name in ["partial", "flat", "reversed", "valid"]:
            expected = ("demo", "high") if name == "valid" else (None, "none")
            self.assertEqual(report["observed"][name],
                             {"l1_best": expected[0], "tier": expected[1], "base_api": 7, "class": None})


if __name__ == "__main__":
    unittest.main()
