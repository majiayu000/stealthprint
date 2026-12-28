"""Blind accuracy test for the L1 tokenizer verdict.

run:   probe every model in eval/blind_truth.json through `survey` (billable,
       roughly 25 short requests per model) and append rows to a JSONL file.
score: read that JSONL and grade each verdict against the truth file. The
       verdict is computed from count deltas alone; model names never reach
       the scorer, so the test is blind by construction.

    python scripts/blind_eval.py run --base-url https://openrouter.ai/api/v1 --out blind.jsonl --max-requests 400
    python scripts/blind_eval.py score blind.jsonl
"""
import argparse
import json
import os
import sys

TRUTH = os.path.join(os.path.dirname(__file__), "..", "eval", "blind_truth.json")


def _nonpositive_delta(row):
    return any(d <= 0 for d in (row.get("deltas") or {}).values())


def verdict(row, high=1.0, medium=0.8):
    """(candidate or None, tier) from a survey row's L1 scores."""
    if not row.get("complete") or _nonpositive_delta(row):
        return None, "none"
    best = row.get("best")
    score = (row.get("scores") or {}).get(best) if best else None
    if not score or not score.get("n"):
        return None, "none"
    ratio = score["exact"] / score["n"]
    if ratio >= high:
        return best, "high"
    if ratio >= medium:
        return best, "medium"
    return None, "none"


def same(a, b, groups):
    return a == b or any(a in g and b in g for g in groups)


def _spec(value):
    """Truth entries are a candidate name / null, or {"vocab": ..., "vendor": ...}."""
    return value if isinstance(value, dict) else {"vocab": value, "vendor": None}


def vendor_outcome(guess, vendor, truth, groups):
    """Vendor attribution: shared vocabularies cannot name a single vendor."""
    if not vendor or not guess:
        return None
    vendors = truth.get("candidate_vendor", {})
    group = next((g for g in groups if guess in g), {guess})
    implied = {vendors.get(c) for c in group}
    if len(implied - {None}) > 1:
        return "ambiguous"
    if None in implied:
        return None  # Incomplete metadata cannot establish a vendor.
    return "correct" if implied == {vendor} else "wrong"


def score_rows(rows, truth):
    groups = [set(g) for g in truth.get("equivalent", [])]
    expected = {k: _spec(v) for k, v in truth["models"].items()}
    graded, invalid = [], {}
    for row in rows:
        model = row.get("model")
        if model not in expected or not row.get("complete"):
            continue
        # Every probe adds nonempty text, so a nonpositive delta means the
        # endpoint's counter is not text-proportional; no vocabulary verdict.
        if _nonpositive_delta(row):
            invalid[model] = "nonpositive_delta"
            continue
        guess, tier = verdict(row)
        want = expected[model]["vocab"]
        if want is None:
            outcome = "false_positive" if guess else "correct_reject"
        elif guess is None:
            outcome = "miss"
        else:
            outcome = "correct" if same(guess, want, groups) else "wrong"
        graded.append({"model": model, "expected": want, "verdict": guess, "tier": tier, "outcome": outcome,
                       "vendor": vendor_outcome(guess, expected[model]["vendor"], truth, groups)})

    def rate(items, good):
        return round(sum(i["outcome"] in good for i in items) / len(items), 3) if items else None

    positives = [g for g in graded if g["expected"] is not None]
    negatives = [g for g in graded if g["expected"] is None]
    claimed = [g for g in graded if g["verdict"]]
    by_tier = {}
    for tier in ("high", "medium"):
        items = [g for g in claimed if g["tier"] == tier]
        by_tier[tier] = {"n": len(items), "precision": rate(items, {"correct"})}
    attributed = [g for g in graded if g["vendor"]]
    return {
        "vendor_attribution": {o: sum(g["vendor"] == o for g in attributed)
                               for o in ("correct", "ambiguous", "wrong")},
        "graded": len(graded), "invalid": invalid,
        "missing": sorted(set(expected) - {g["model"] for g in graded} - set(invalid)),
        "positive_accuracy": rate(positives, {"correct"}),
        "negative_reject_rate": rate(negatives, {"correct_reject"}),
        "precision_by_tier": by_tier,
        "rows": graded,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--base-url", default=None, help="defaults to the truth file's base_url")
    p.add_argument("--api-key", default=os.environ.get("STEALTHPRINT_API_KEY"))
    p.add_argument("--tokenizers", default="tok")
    p.add_argument("--out", required=True)
    p.add_argument("--max-requests", type=int, required=True,
                   help="hard cap on requests, counted across resumes in <out>.budget")
    p.add_argument("--truth", default=TRUTH)
    p = sub.add_parser("score")
    p.add_argument("jsonl", nargs="+", help="one or more measurement files; later rows win")
    p.add_argument("--truth", default=TRUTH)
    args = ap.parse_args(argv)
    truth = json.load(open(args.truth, encoding="utf-8"))

    if args.cmd == "run":
        args.base_url = args.base_url or truth.get("base_url") or os.environ.get("STEALTHPRINT_BASE_URL")
        if not args.base_url or not args.api_key:
            sys.exit("run needs --base-url and --api-key (or STEALTHPRINT_BASE_URL / STEALTHPRINT_API_KEY)")
        from stealthprint.client import ChatClient
        from stealthprint import survey
        from stealthprint.survey import BudgetExhausted, RequestBudget

        try:
            budget = RequestBudget(args.max_requests, args.out + ".budget")
        except BudgetExhausted as error:
            sys.exit(str(error))

        class BudgetedClient(ChatClient):
            def request(self, *a, **k):
                budget.take()
                return super().request(*a, **k)

        def factory(model):
            return BudgetedClient(model=model or "probe", base_url=args.base_url, api_key=args.api_key)

        models = sorted(truth["models"]) + [m for m in truth.get("observe", []) if m not in truth["models"]]
        try:
            survey.run_survey(factory, models, tokenizers_dir=args.tokenizers, out_path=args.out)
        except BudgetExhausted as error:
            print("stopped: %s; finished rows are kept in %s" % (error, args.out), file=sys.stderr)
        print("requests sent: %d of %d" % (budget.spent, budget.limit), file=sys.stderr)
        return
    latest = {}
    for path in args.jsonl:
        with open(path, encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    row = json.loads(line)
                    latest[row["model"]] = row  # later files and lines replace earlier attempts
    rows = list(latest.values())
    result = score_rows(rows, truth)
    result["observed"] = {r["model"]: {"l1_best": verdict(r)[0], "tier": verdict(r)[1], "base_api": r.get("base_api"),
                                       "class": r.get("class")}
                          for r in rows if r.get("model") in truth.get("observe", [])}
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
