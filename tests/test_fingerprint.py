import json
import os
import tempfile
import unittest
from unittest import mock

from stealthprint import fingerprint as fp
from stealthprint import layers
from stealthprint.client import ChatClient, parse_sse_chunks


def sse(*events):
    return "\n\n".join("data: " + json.dumps(e) for e in events) + "\n\ndata: [DONE]\n"


class SSEChunkTests(unittest.TestCase):
    def test_keeps_each_delta_and_usage(self):
        raw = sse({"choices": [{"delta": {"reasoning_content": "think"}}]},
                  {"choices": [{"delta": {"content": "The"}}]},
                  {"choices": [{"delta": {"content": " quick"}}]},
                  {"choices": [{"delta": {}, "finish_reason": "stop"}],
                   "usage": {"completion_tokens": 7, "completion_tokens_details": {"reasoning_tokens": 1}}})
        out = parse_sse_chunks(raw)
        self.assertEqual(out["chunks"], ["The", " quick"])
        self.assertEqual(out["reasoning_chunks"], 1)
        self.assertEqual(out["finish_reason"], "stop")
        self.assertEqual(out["usage"]["completion_tokens"], 7)

    def test_ignores_garbage_lines(self):
        out = parse_sse_chunks(": keep-alive\ndata: not json\ndata: [1,2]\n" + sse({"choices": [{"delta": {"content": "x"}}]}))
        self.assertEqual(out["chunks"], ["x"])


class BoundaryTests(unittest.TestCase):
    def test_identical_segmentation_scores_one(self):
        a = ["The", " quick", " brown"]
        self.assertEqual(fp.boundary_scores(a, a), (3, 0, 0))
        self.assertEqual(fp.f1(3, 0, 0), 1.0)

    def test_split_word_counts_false_positive(self):
        tp, fpos, fn = fp.boundary_scores([" fox"], [" ", "fox"])
        self.assertEqual((tp, fpos, fn), (1, 1, 0))
        self.assertLess(fp.f1(tp, fpos, fn), 1.0)

    def test_strip_whitespace_edges(self):
        self.assertEqual(fp.strip_ws_edges(["\n", "a", " b", " "]), ["a", " b"])

    def test_key_pattern_marks_observed_split_and_unknown(self):
        samples = [{"pieces": ["The", " quick", " ", "fox"]}, {"pieces": ["学习", "机", "器"]}]
        pattern = fp.key_pattern_from_pieces(samples)
        keys = dict(zip(fp.KEY_TOKENS, pattern))
        self.assertEqual(keys["学习"], "1")
        self.assertEqual(keys["机器"], ".")
        self.assertEqual(keys[" fox"], ".")
        self.assertEqual(keys["안녕하세요"], "?")


class ErrorClassifierTests(unittest.TestCase):
    def test_sglang_pd_serde_stack(self):
        text = ('Upstream request failed: [prefill_bad_request] Prefill server error (400 Bad Request): '
                '{"message":"max_completion_tokens is too large: 99999999.This model supports at most '
                '1048576 completion tokens."} [airlock_error] invalid type: string "abc", expected i64 at line 1 column 9')
        out = fp.classify_error(text)
        for tag in ("sglang", "pd_disaggregated", "rust_serde", "airlock_gateway"):
            self.assertIn(tag, out["tags"])
        self.assertEqual(out["limits"]["max_completion"], 1048576)

    def test_vendor_signatures(self):
        cases = {
            "gemini_api": "Invalid value at 'generation_config.seed' (TYPE_INT32)",
            "anthropic_api": "max_tokens: 99999999 > 128000, which is the maximum allowed number of output tokens",
            "minimax_api": "model[MiniMax-M3.1-Flash] does not support max tokens > 524288 (2013)",
            "dashscope_api": "Range of max_tokens should be [1, 131072]",
        }
        for tag, text in cases.items():
            with self.subTest(tag=tag):
                self.assertIn(tag, fp.classify_error(text)["tags"])
        self.assertEqual(fp.classify_error(cases["anthropic_api"])["limits"]["max_completion"], 128000)

    def test_context_limit(self):
        out = fp.classify_error("The input (1048576 tokens) is longer than the model's context length (1048576 tokens).")
        self.assertEqual(out["limits"]["context"], 1048576)


class VisionFitTests(unittest.TestCase):
    PULSE = [(32, 32, 4), (64, 64, 7), (256, 256, 52), (512, 512, 172),
             (1024, 1024, 679), (2048, 2048, 2707), (1024, 256, 185)]

    def test_recovers_40px_plus_3(self):
        fit = fp.fit_grid_formula(self.PULSE)
        self.assertEqual((fit["kind"], fit["patch"], fit["const"], fit["exact"]), ("grid", 40, 3, 7))

    def test_fixed_cost(self):
        fit = fp.fit_grid_formula([(32, 32, 1091), (1024, 1024, 1091)])
        self.assertEqual(fit["kind"], "fixed")

    def test_errors_ignored(self):
        fit = fp.fit_grid_formula([(32, 32, None), (64, 64, "x")])
        self.assertEqual(fit["kind"], "none")


def chat_usage(prompt_tokens):
    return {"usage": {"prompt_tokens": prompt_tokens}, "choices": [{"message": {"content": "red"}}]}, None


class VisionGridZeroUsageTests(unittest.TestCase):
    """Some lines report usage 0 on a fraction of requests; a text prompt never costs 0 tokens."""

    def grid(self, *prompt_tokens):
        client = ChatClient(model="t", base_url="https://example.invalid/v1", api_key="dummy")
        with mock.patch.object(client, "chat", side_effect=[chat_usage(n) for n in prompt_tokens]) as chat:
            out = fp.vision_grid(client, sizes=[(32, 32), (64, 64)], verbose=False)
        return out, chat.call_count

    def tokens(self, out):
        return {r["size"]: r.get("tokens") for r in out["rows"]}

    def test_counts_are_image_requests_minus_the_text_control(self):
        out, calls = self.grid(21, 23, 26)
        self.assertEqual(self.tokens(out), {"32x32": 2, "64x64": 5})
        self.assertEqual(calls, 3)

    def test_zero_control_is_retried_instead_of_shifting_every_size(self):
        out, _ = self.grid(0, 21, 23, 26)
        self.assertEqual(out["text_only_prompt_tokens"], 21)
        self.assertEqual(self.tokens(out), {"32x32": 2, "64x64": 5})

    def test_zero_image_request_is_retried_instead_of_recorded_as_negative(self):
        out, _ = self.grid(21, 23, 0, 26)
        self.assertEqual(self.tokens(out), {"32x32": 2, "64x64": 5})

    def test_image_request_stuck_at_zero_is_a_failed_row_not_a_count(self):
        out, calls = self.grid(21, 0, 0, 0, 26)
        self.assertEqual(calls, 5)
        self.assertIn("stayed 0", out["rows"][0]["error"])
        self.assertEqual(self.tokens(out), {"32x32": None, "64x64": 5})
        self.assertEqual(fp.build_profile("m", vision=out)["vision"]["tokens"], {"32x32": None, "64x64": 5})

    def test_control_stuck_at_zero_stops_before_image_requests(self):
        out, calls = self.grid(0, 0, 0)
        self.assertEqual(out["error"], "text-only control failed")
        self.assertIn("stayed 0", out["detail"])
        self.assertEqual(calls, 3)


class ProfileMatchTests(unittest.TestCase):
    def test_match_requires_all_hard_layers(self):
        l1 = {"p%d" % i: i for i in range(8)}
        a = {"model": "a", "l1_delta": l1, "vision": {"tokens": {"64x64": 7, "256x256": 9}}}
        same = {"model": "b", "l1_delta": dict(l1), "vision": {"tokens": {"64x64": 7, "256x256": 9}}}
        other = {"model": "c", "l1_delta": dict(l1, p0=99), "vision": {"tokens": {"64x64": 9, "256x256": 1}}}
        rows = fp.match_profile(a, {"a": a, "b": same, "c": other})
        self.assertEqual([r["model"] for r in rows], ["b", "c"])
        self.assertEqual(rows[0]["verdict"], "match")
        self.assertEqual(rows[1]["verdict"], "different")

    def test_library_directory_with_brackets_is_literal(self):
        with tempfile.TemporaryDirectory() as root:
            for dirname, model in (("run[1]", "wanted"), ("run1", "decoy")):
                directory = os.path.join(root, dirname)
                os.mkdir(directory)
                with open(os.path.join(directory, "profile.json"), "w", encoding="utf-8") as fh:
                    json.dump({"model": model}, fh)
            self.assertEqual(set(fp.load_library(os.path.join(root, "run[1]"))), {"wanted"})

    def test_library_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "m.json"), "w") as fh:
                json.dump({"model": "m", "l1_delta": {"x": 1}}, fh)
            self.assertIn("m", fp.load_library(d))


class FakeCounter:
    """prompt_tokens stub: overhead plus a per-text count."""

    def __init__(self, counter, overhead=100, fail=()):
        self.counter, self.overhead, self.fail = counter, overhead, fail
        self.calls = []

    def prompt_tokens(self, messages, max_tokens=1, extra=None):
        text = messages[0]["content"]
        self.calls.append((text, max_tokens))
        if text in self.fail:
            return None, {"http": 500, "body": "boom"}
        return self.overhead + self.counter(text), None


class TokenizerDifferentialExtraTests(unittest.TestCase):
    def test_request_overrides_reach_every_l1_request(self):
        seen = []

        class Client(FakeCounter):
            def prompt_tokens(self, messages, max_tokens=1, extra=None):
                seen.append(extra)
                return super().prompt_tokens(messages, max_tokens, extra)

        layers.tokenizer_differential(Client(len), probes={"base": "b ", "probes": [["p", "x"]]},
                                      verbose=False, local={}, extra={"max_tokens": 16})
        self.assertEqual(seen, [{"max_tokens": 16}] * 2)


class CountIntegrityTests(unittest.TestCase):
    def test_tokenizer_like_counts_are_trusted(self):
        client = FakeCounter(lambda text: max(1, len(text) // 4))
        out = fp.count_integrity(client, verbose=False)
        self.assertEqual(out["status"], "trusted", out["reasons"])
        self.assertEqual(out["letter_spread"], 0)
        self.assertTrue(all(abs(p["residual"]) <= fp.MAX_ADDITIVITY_RESIDUAL for p in out["pairs"]))

    def test_requests_clear_a_sixteen_token_output_minimum(self):
        client = FakeCounter(lambda text: 1)
        fp.count_integrity(client, verbose=False)
        self.assertEqual({mt for _, mt in client.calls}, {16})

    def test_recorded_crouton_counts_are_untrusted(self):
        # Values measured on crouton-alpha-free, 2026-11-04.
        a, b = fp.INTEGRITY_PAIRS[0]
        seen = {"a": 19939, "b": 19937, "c": 19936, "d": 19937, "e": 19937, "f": 19936, "g": 19936, "h": 19935,
                "x": 19935, a: 19949, b: 19949, a + b: 19958}
        client = FakeCounter(lambda text: seen.get(text, 19935 + len(text) // 4), overhead=0)
        out = fp.count_integrity(client, verbose=False)
        self.assertEqual(out["status"], "untrusted")
        self.assertEqual(out["letter_spread"], 4)
        self.assertEqual(out["pairs"][0]["residual"], -6)
        self.assertEqual(len(out["reasons"]), 2)

    def test_additivity_alone_fails(self):
        a, b = fp.INTEGRITY_PAIRS[1]
        client = FakeCounter(lambda text: 30 if text == a + b else (1 if len(text) == 1 else 10))
        out = fp.count_integrity(client, verbose=False)
        self.assertEqual(out["status"], "untrusted")
        self.assertEqual(out["letter_spread"], 0)

    def test_changing_count_for_same_request_fails(self):
        seen_a = []

        def counter(text):
            if text == "a":
                seen_a.append(1)
                return 1 + len(seen_a)
            return 1 if len(text) == 1 else 10
        out = fp.count_integrity(FakeCounter(counter), verbose=False)
        self.assertFalse(out["repeat_stable"])
        self.assertEqual(out["status"], "untrusted")

    def test_failed_requests_are_incomplete_not_trusted(self):
        client = FakeCounter(lambda text: 1 if len(text) == 1 else 10, fail=("x",))
        out = fp.count_integrity(client, verbose=False)
        self.assertEqual(out["status"], "incomplete")
        self.assertIn("x", out["failures"])
        self.assertTrue(all("residual" not in p for p in out["pairs"]))


class EvidenceExclusionTests(unittest.TestCase):
    L1 = {"p%d" % i: i for i in range(8)}

    def test_thin_agreement_is_insufficient_not_match(self):
        a = {"model": "a", "l1_delta": {"x": 1, "y": 2}}
        b = {"model": "b", "l1_delta": {"x": 1, "y": 2}}
        rows = fp.match_profile(a, {"b": b})
        self.assertEqual(rows[0]["verdict"], "insufficient")
        self.assertEqual(fp.match_status(rows), "insufficient")

    def test_thin_disagreement_still_refutes(self):
        a = {"model": "a", "l1_delta": {"x": 1, "y": 2}}
        b = {"model": "b", "l1_delta": {"x": 1, "y": 3}}
        rows = fp.match_profile(a, {"b": b})
        self.assertEqual(rows[0]["verdict"], "different")
        self.assertEqual(fp.match_status(rows), "no_match")

    def test_thin_vision_does_not_upgrade_full_l1_conflict(self):
        a = {"model": "a", "l1_delta": self.L1, "vision": {"tokens": {"64x64": 7}}}
        b = {"model": "b", "l1_delta": dict(self.L1, p0=99), "vision": {"tokens": {"64x64": 7}}}
        self.assertEqual(fp.match_profile(a, {"b": b})[0]["verdict"], "different")

    def test_no_overlap_means_both_sides_have_other_evidence(self):
        a = {"model": "a", "l1_delta": self.L1}
        b = {"model": "b", "vision": {"tokens": {"64x64": 7, "256x256": 9}}}
        rows = fp.match_profile(a, {"b": b})
        self.assertEqual(rows[0]["verdict"], "no_overlap")
        self.assertEqual(fp.match_status(rows), "insufficient")

    def test_response_meta_is_recorded_but_never_compared(self):
        meta = {"responses": 3, "header_names": {"server": 3}}
        prof = fp.build_profile("m", response_meta=meta)
        self.assertEqual(prof["response_meta"], meta)
        self.assertNotIn("response_meta", fp.build_profile("m", response_meta={"responses": 0}))
        a = dict(prof, l1_delta=self.L1)
        b = {"model": "b", "l1_delta": self.L1, "response_meta": {"responses": 1, "header_names": {"via": 1}}}
        self.assertEqual(fp.match_profile(a, {"b": b})[0]["verdict"], "match")

    def test_untrusted_target_drops_count_layers(self):
        target = {"model": "t", "count_integrity": {"status": "untrusted"}, "l1_delta": self.L1,
                  "vision": {"tokens": {"64x64": 7}}}
        peer = {"model": "p", "l1_delta": {"x": 9, "y": 9}, "vision": {"tokens": {"64x64": 9}}}
        row = fp.match_profile(target, {"p": peer})[0]
        self.assertEqual(row["verdict"], "insufficient")
        self.assertTrue(row["count_untrusted"])
        self.assertNotIn("l1", row)
        self.assertNotIn("vision", row)

    def test_untrusted_library_entry_drops_count_layers(self):
        target = {"model": "t", "l1_delta": self.L1}
        peer = {"model": "p", "l1_delta": self.L1, "count_integrity": {"status": "untrusted"}}
        self.assertEqual(fp.match_profile(target, {"p": peer})[0]["verdict"], "insufficient")

    def test_trusted_and_unchecked_profiles_still_compare(self):
        target = {"model": "t", "count_integrity": {"status": "trusted"}, "l1_delta": self.L1}
        peer = {"model": "p", "l1_delta": self.L1}
        self.assertEqual(fp.match_profile(target, {"p": peer})[0]["verdict"], "match")

    def test_all_zero_vision_is_not_agreement(self):
        zero = {"tokens": {"64x64": 0, "256x256": 0}}
        a = {"model": "a", "l1_delta": {"x": 1, "y": 2}, "vision": zero}
        b = {"model": "b", "l1_delta": {"x": 5, "y": 2}, "vision": zero}
        row = fp.match_profile(a, {"b": b})[0]
        self.assertEqual(row["verdict"], "different")
        self.assertTrue(row["vision_uncounted"])
        self.assertNotIn("vision", row)

    def test_segmentation_requires_the_same_echoed_text(self):
        def compare(left, right):
            def profile(model, samples):
                return {"model": model, "segmentation": {"per_token_chunks": True, "samples": [
                    {"name": name, "pieces": pieces} for name, pieces in samples.items()]}}
            return fp.match_profile(profile("a", left), {"b": profile("b", right)})[0]

        left = {"s": ["ab", " cd"]}
        for pieces in (["wx", " yz"], ["w", "xyz"]):
            with self.subTest(pieces=pieces):
                result = compare(left, {"s": pieces})
                self.assertEqual(result["verdict"], "no_overlap")
                self.assertNotIn("segmentation_f1", result)
        self.assertEqual(compare(left, {"s": ["ab", " cd"]})["verdict"], "match")
        self.assertEqual(compare(left, {"s": ["a", "b cd"]})["verdict"], "different")
        self.assertEqual(compare(dict(left, shared=["ok"]),
                                 {"s": ["w", "xyz"], "shared": ["ok"]})["segmentation_f1"], 1.0)

    def test_batched_stream_is_not_segmentation_evidence(self):
        batched = {"per_token_chunks": False, "samples": [{"name": "s", "pieces": ["ab cd"]}]}
        per_token = {"per_token_chunks": True, "samples": [{"name": "s", "pieces": ["ab", " cd"]}]}
        row = fp.match_profile({"model": "a", "segmentation": batched},
                               {"b": {"model": "b", "segmentation": per_token}})[0]
        self.assertEqual(row["verdict"], "insufficient")
        self.assertTrue(row["segmentation_unusable"])
        self.assertNotIn("segmentation_f1", row)

    def test_build_profile_records_integrity(self):
        prof = fp.build_profile("m", integrity={"status": "untrusted"})
        self.assertTrue(fp.counts_untrusted(prof))


class SegmentationLayerTests(unittest.TestCase):
    def setUp(self):
        self.client = ChatClient(model="t", base_url="https://example.invalid/v1", api_key="dummy")

    def test_per_token_check_and_no_tokenizers(self):
        def fake(messages, max_tokens=0, extra=None):
            return {"chunks": ["The", " quick"], "usage": {"completion_tokens": 6,
                    "completion_tokens_details": {"reasoning_tokens": 2}}}, None
        with mock.patch.object(self.client, "stream_chat", side_effect=fake):
            out = fp.segmentation(self.client, tokenizers_dir=None,
                                  texts=[("a", "The quick"), ("b", "The quick")], verbose=False)
        self.assertTrue(out["per_token_chunks"])
        self.assertEqual(out["offsets"], [2])
        self.assertEqual(out["usable"], 2)

    def test_inconsistent_offsets_warn(self):
        usages = iter([4, 9])

        def fake(messages, max_tokens=0, extra=None):
            return {"chunks": ["The quick"], "usage": {"completion_tokens": next(usages)}}, None
        with mock.patch.object(self.client, "stream_chat", side_effect=fake):
            out = fp.segmentation(self.client, tokenizers_dir=None,
                                  texts=[("a", "The quick"), ("b", "The quick")], verbose=False)
        self.assertFalse(out["per_token_chunks"])
        self.assertIn("warning", out)

    def test_tokenizers_load_before_any_streamed_request(self):
        # A missing dependency or unreadable candidate must stop the run before requests are paid for.
        def fake(messages, max_tokens=0, extra=None):
            return {"chunks": ["The", " quick"], "usage": {"completion_tokens": 2}}, None
        with mock.patch.object(fp, "load_local_tokenizers", side_effect=RuntimeError("missing dependency")), \
             mock.patch.object(self.client, "stream_chat", side_effect=fake) as stream, \
             self.assertRaises(RuntimeError):
            fp.segmentation(self.client, tokenizers_dir="tok", texts=[("a", "The quick"), ("b", "The quick")],
                            verbose=False)
        stream.assert_not_called()


if __name__ == "__main__":
    unittest.main()
