"""Gateway census (codified from the 2026-09-17 OpenCode free-tier survey).

Classify every catalog model by reachability first — a visible catalog entry
is not a usable model (62/71 entries were 401 credit-walled) — then run the
L1 tokenizer differential on the reachable ones and score against the local
vocab candidates. Models whose /chat/completions fails fall back to /responses
with the same retry budget (the Muse line only speaks the Responses API).
"""

import json
import os
import threading
import time
from datetime import datetime, timezone

from .i18n import t, load_probes
from .layers import encode_len, load_local_tokenizers, tokenizer_sources
from .client import nonzero_prompt_tokens, retryable, require_openai

try:
    import fcntl
except ImportError:  # Windows has no flock; runs sharing a budget file can then overshoot by the takes in flight
    fcntl = None

# 12-probe discriminating subset used by the 2026-09-17 census.
SURVEY_PROBES = ["zh_long", "emoji_zwj", "digits", "ja", "ko", "fr", "ru", "thai",
                 "code_indent", "url_sym", "cjk_rare", "mixed_code_zh"]


class BudgetExhausted(RuntimeError):
    pass


class RequestBudget:
    """Hard request cap that survives resumed runs; spent is saved before each send.

    The count is the one in the file: each take reads it again under <path>.lock, so runs
    that share a file share one cap, and replaces the file whole, so a save that fails
    leaves the last count. A file without a count stops the run instead of counting as 0."""

    def __init__(self, limit, path):
        self.limit, self.path = limit, path
        self._lock = threading.Lock()
        self.spent = self._saved()

    def _saved(self):
        if not os.path.exists(self.path):
            return 0
        text = None
        try:
            with open(self.path, encoding="utf-8") as stream:
                text = stream.read()
            spent = int(text)
        except ValueError:
            spent = -1
        if spent < 0:
            raise BudgetExhausted("%s holds no usable request count (%r), so the cap cannot be checked; write the "
                                  "number of requests already sent into it, or delete it to start from 0"
                                  % (self.path, text))
        return spent

    def take(self):
        with self._lock, open(self.path + ".lock", "a") as lock:
            if fcntl:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                except OSError as error:
                    raise BudgetExhausted(
                        "cannot lock shared request budget %s; no request reserved: %s"
                        % (self.path, error)
                    ) from error
            self.spent = max(self.spent, self._saved())
            if self.spent >= self.limit:
                raise BudgetExhausted("request budget of %d used up" % self.limit)
            temporary = self.path + ".tmp"
            with open(temporary, "w", encoding="utf-8") as stream:
                stream.write(str(self.spent + 1))
            os.replace(temporary, self.path)
            self.spent += 1


def classify_error(err):
    """Map a client error dict to a census class name."""
    http = (err or {}).get("http")
    body = str((err or {}).get("body", "")).lower()
    if "creditserror" in body:
        return "paid_401"
    if http == 401:
        return "authentication_401"
    if http == 429:
        return "rate_limited_429"
    if http in (500, 502, 503):
        return "upstream_5xx"
    if http == 400:
        return "bad_request_400"
    if http is None:
        return "timeout_or_network"
    return "other_http_%s" % http


def _pt_chat(client, text, retries, delay):
    err = {"http": None, "body": "not called"}
    for attempt in range(retries + 1):
        pt, err = nonzero_prompt_tokens(client, [{"role": "user", "content": text}], max_tokens=16)
        if pt is not None:
            return pt, None
        if not retryable(err) or attempt == retries:
            break
        if delay:
            time.sleep(delay)
    return None, err


def _pt_responses(client, model, text, retries, delay):
    err = {"http": None, "body": "not called"}
    for attempt in range(retries + 1):
        d, err = client.request("POST", "/responses",
                                body={"model": model, "input": text, "max_output_tokens": 16})
        if not err:
            usage = d.get("usage")
            if not isinstance(usage, dict) or type(usage.get("input_tokens")) is not int or usage["input_tokens"] < 0:
                err = {"http": 200, "body": "invalid or missing input_tokens in usage", "detail": d}
            else:
                return usage["input_tokens"], None
        if not retryable(err) or attempt == retries:
            break
        if delay:
            time.sleep(delay)
    return None, err


def _score(deltas, local_deltas, base_pt, local_base):
    common = [p for p in deltas if p in local_deltas]
    if not common:
        return None
    exact = sum(1 for p in common if deltas[p] == local_deltas[p])
    mae = sum(abs(deltas[p] - local_deltas[p]) for p in common) / len(common)
    return {"exact": exact, "n": len(common), "mae": round(mae, 2),
            "wrapper": base_pt - local_base}


def _measure(client_factory, model, base_text, probe_texts, retries, delay):
    """Probe one model. Returns (row_or_None, class_or_None, error_detail)."""
    client = client_factory(model)
    require_openai(client)
    base_pt, err = _pt_chat(client, base_text, retries, delay)
    mode = "chat"
    if base_pt is None:
        base_pt, err2 = _pt_responses(client, model, base_text, retries, delay)
        if base_pt is None:
            classes = (classify_error(err), classify_error(err2))
            if "paid_401" in classes:
                cls = "paid_401"
            elif "rate_limited_429" in classes:
                cls = "rate_limited_429"
            else:
                cls = classes[0]
            return None, cls, {"chat": err, "responses": err2}
        mode = "responses"

    deltas, fails, errors = {}, 0, {}
    for name, text in probe_texts:
        pt = None
        if mode == "chat":
            pt, error = _pt_chat(client, text, retries, delay)
        else:
            pt, error = _pt_responses(client, model, text, retries, delay)
        if pt is None:
            errors[name] = error
            fails += 1
            continue
        deltas[name] = pt - base_pt
    return {"mode": mode, "base_api": base_pt, "deltas": deltas, "fails": fails, "errors": errors}, None, None


def _done_models(out_path, experiment):
    done = set()
    with open(out_path, encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
            except ValueError as error:
                raise ValueError(f"Invalid survey JSON at line {number}; use a new output file or repair it") from error
            if not line.endswith("\n"):
                raise ValueError(f"Unterminated survey line {number}; repair it before appending")
            if not isinstance(row, dict) or row.get("experiment") != experiment:
                raise ValueError("Survey configuration differs; use a new output file")
            if row.get("complete"):
                done.add(row["model"])
    return done


def run_survey(client_factory, models, tokenizers_dir="tok", probe_names=None,
               filter_sub=None, max_models=0, out_path=None, delay=0.5,
               retries=1, verbose=True):
    """Census the gateway catalog. client_factory(model_id) -> chat client;
    client_factory(None) is only used for catalog fetching by the CLI."""
    if retries < 0 or delay < 0 or max_models < 0:
        raise ValueError("retries, delay and max_models must be nonnegative")
    if probe_names is None:
        probe_names = SURVEY_PROBES
    pr = load_probes()
    base_text = pr["base"]
    probe_map = dict(pr["probes"])
    missing = [p for p in probe_names if p not in probe_map]
    if missing:
        raise ValueError("unknown probes: %s" % ", ".join(missing))
    probe_texts = [(p, base_text + probe_map[p]) for p in probe_names]

    local = load_local_tokenizers(tokenizers_dir)
    local_base, local_deltas = {}, {}
    for name, tk in local.items():
        b = encode_len(name, tk, base_text)
        local_base[name] = b
        local_deltas[name] = {p: encode_len(name, tk, text) - b for p, text in probe_texts}

    experiment = None
    if out_path and models:
        client = client_factory(models[0])
        require_openai(client)
        if not isinstance(client.base_url, str) or not client.base_url:
            raise ValueError("A survey output requires an explicit client base_url")
        experiment = {"base_url": client.base_url, "transport": getattr(client, "transport", "openai"),
                      "base": base_text, "probes": probe_texts,
                      "tokenizers": tokenizer_sources(tokenizers_dir, local),
                      "retries": retries, "delay": delay}
        # JSON normalizes tuple probe rows so comparison survives a round trip.
        experiment = json.loads(json.dumps(experiment))
    # A repeated catalog id is the same endpoint: survey it once per pass.
    todo = list(dict.fromkeys(m for m in models if not filter_sub or filter_sub in m))
    if out_path and os.path.exists(out_path):
        done = _done_models(out_path, experiment)
        todo = [m for m in todo if m not in done]
        if done and verbose:
            print(t("survey.resume", n=len(done), path=out_path))
    if out_path:
        with open(out_path, "a", encoding="utf-8"):
            pass
    if max_models > 0:
        todo = todo[:max_models]

    result = {"catalog_size": len(models), "surveyed": len(todo),
              "classes": {}, "measured": {}}
    for i, model in enumerate(todo, 1):
        row, cls, detail = _measure(client_factory, model, base_text,
                                    probe_texts, retries, delay)
        if row is None:
            result["classes"].setdefault(cls, []).append(model)
            if verbose:
                print(t("survey.model_class", model=model, cls=cls,
                        detail=str((detail or {}).get("chat"))[:60]))
        else:
            scores = {}
            for name in local:
                s = _score(row["deltas"], local_deltas[name],
                           row["base_api"], local_base[name])
                if s:
                    scores[name] = s
            row["best"] = max(scores, key=lambda k: (scores[k]["exact"], -scores[k]["mae"])) if scores else None
            row["scores"] = scores
            result["measured"][model] = row
            if verbose:
                s = scores.get(row["best"]) or {}
                print(t("survey.model_ok", model=model, mode=row["mode"],
                        base=row["base_api"], best=row["best"] or "-",
                        exact=s.get("exact", 0), n=s.get("n", 0), mae=s.get("mae", "-")))
        if out_path:
            payload = {"model": model, "class": cls, "experiment": experiment,
                       "measured_at": datetime.now(timezone.utc).isoformat(),
                       "complete": row is not None and row["fails"] == 0 and bool(row["deltas"])}
            payload.update(row or {})
            if detail:
                payload["error_detail"] = detail
            with open(out_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        if delay and i < len(todo):
            time.sleep(delay)

    if verbose:
        print(t("survey.summary", catalog=len(models),
                measured=len(result["measured"]),
                paid=len(result["classes"].get("paid_401", []))))
    return result
