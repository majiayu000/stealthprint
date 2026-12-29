# stealthprint

[English](https://github.com/majiayu000/stealthprint/blob/main/README.md) · [中文](https://github.com/majiayu000/stealthprint/blob/main/README.zh-CN.md)

A reusable library for fingerprinting stealth / anonymous models served behind
any OpenAI-compatible endpoint. The library is **bound to no model name** —
endpoint, model id, and API key are always passed explicitly; switching to a
new model means changing two parameters and rerunning the same playbook.

[First investigation](#first-investigation-compare-tokenizers-before-larger-probes) · [Layer reference](#layer-reference) · [Case studies](#case-studies)

## Install

Install the [v0.2.0 source](https://github.com/majiayu000/stealthprint/tree/v0.2.0)
from GitHub with Python 3.9+ and Git. In a virtual environment, run:

```bash
python -m pip install "stealthprint[all] @ git+https://github.com/majiayu000/stealthprint.git@v0.2.0"
stealthprint --help
```

This includes tokenizers, tiktoken and Pillow. For the base package, omit
`[all]`. To install the CLI in isolation instead, choose one of these commands:

```bash
pipx install "stealthprint[all] @ git+https://github.com/majiayu000/stealthprint.git@v0.2.0"
# or
uv tool install "stealthprint[all] @ git+https://github.com/majiayu000/stealthprint.git@v0.2.0"
```

These commands use the Git tag directly. They need neither a PyPI release
of stealthprint nor a wheel attached to the GitHub release. To try unreleased
changes, replace `@v0.2.0` with `@main`.

Clone the repository if you need `fetch_tokenizers.sh`, `tokenizers.lock`,
the `fingerprints/` library or the website build scripts.

## Investigation website

Build the static archive with multidimensional fingerprints, case-specific
evidence, open questions, an evidence-reading guide, reproduction instructions,
and the issue #9 offline template experiment:

```bash
pip install -e ".[site]"
python scripts/build_site.py
python -m http.server 5572 --bind 127.0.0.1 --directory site/dist
```

Check that port 5572 is available, then open `http://127.0.0.1:5572`.
Deploy `site/dist/` to a static host. Editorial summaries and case associations
live in `site/cases.json`; reports and chart data come from `docs/`. Downloadable
JSON files retain the exact source bytes.

## Live model monitoring

[Open the model watch](https://majiayu000.github.io/stealthprint/updates/) for public catalog changes, source health, dated reports, and downloadable evidence. The `model-site` workflow schedules checks every five minutes; some sources refresh every fifteen minutes and GitHub scheduling can be delayed. Observations and compressed response evidence persist on the separate `monitor-data` branch.

Initial catalogs establish baselines without announcing old models as new. A failed source keeps its saved evidence while other sources continue. Catalog presence, source-reported releases, and independent API measurements remain separate. No model inference calls or model credentials are used.

See the [design and operational acceptance record](https://github.com/majiayu000/stealthprint/blob/main/docs/model-monitoring-design.zh-CN.md) for the source list and rollback procedure.

## CLI

```bash
export STEALTHPRINT_BASE_URL="https://api.example.com/v1"
export STEALTHPRINT_MODEL="mystery-model"
export STEALTHPRINT_API_KEY="sk-..."
export STEALTHPRINT_LANG=zh          # en (default) | zh

stealthprint tokenizer --tokenizers tok/   # L1: vocab differential (run first: cheapest + hardest evidence)
stealthprint wrapper                       # L2: chat-template overhead constant
stealthprint context                       # L3: context limit + needle retrieval
stealthprint errors                        # L4: error envelope family (serving-stack language)
stealthprint vision                        # L6: vision ground truth (colors + token slope)
stealthprint vision --repeats 24           # L6: repeated identical 64x64 probe (backend mix)
stealthprint video                         # L6: video_url / type:video content-block shapes
stealthprint catalog --family glm          # L7: same-gateway A/B vs named catalog siblings
stealthprint survey --out census.jsonl     # census the whole catalog: classify reachability
                                           # (paid-walled / rate-limited / upstream errors), then
                                           # L1-probe the reachable models (--max-models model-count limit,
                                           # resume-safe via the jsonl, Muse-style /responses fallback)
```

Every identity parameter can also be passed per command:
`stealthprint --base-url ... --model ... --api-key ... tokenizer`.
Global flags work before or after the subcommand. Add `--json` for
JSON only on stdout; progress goes to stderr. Use `--record requests.jsonl`
to preserve timestamped requests, raw responses and errors without authentication headers.
Response headers are saved by name; values are kept only for `content-type`, `server`, `via`,
`x-powered-by` and `x-*-model`, so cookies and trace ids stay out of the file.

## Watching catalogs for new models

```bash
stealthprint watch --state watch-state                     # OpenRouter, no key needed
STEALTHPRINT_SOURCE_API_KEY=... stealthprint watch --source https://api.example.com/v1/models --state watch-state
stealthprint watch --fingerprint --base-url https://openrouter.ai/api/v1 --api-key ... --tokenizers tok/
```

Each run stores the catalog under `watch-state/<source>/latest.json` and appends
`added` / `removed` events to `sightings.jsonl`. The first run is a silent baseline.
Run it from cron. A run that starts while another is still working on the same source
exits with an error and does nothing. `--fingerprint` adds L1 survey evidence to new ids (billable);
`--webhook URL` posts new events. A redirect from the catalog or the webhook is
reported as an error and never followed, so the key stays with the host you named.
Events the webhook did not accept stay in `webhook-pending.jsonl` and are sent again
on the next `--webhook` run, so a receiver can see an event twice.
A sighting says when an id appeared, not who
built it, and `stealth_hint` is a naming heuristic.
[Backtest on 180 archived OpenRouter catalogs](https://github.com/majiayu000/stealthprint/blob/main/docs/watch-backtest.zh-CN.md):
all 10 confirmed stealth releases appeared before launch, median 7 days early.
`scripts/blind_eval.py` measures L1 verdict accuracy on named models.

## First investigation: compare tokenizers before larger probes

1. Install the fingerprint dependencies (`stealthprint[all]`) and fetch the
   [candidate tokenizer files](#fetching-comparison-tokenizers). Set the endpoint,
   model and API-key environment variables shown above.
2. Inspect `stealthprint tokenizer --help`, then run
   `stealthprint tokenizer --tokenizers tok/ --json`. Target API calls may be
   billable; comparing the returned counts with local candidates adds no model
   requests. Repeats and additional layers create more requests.
3. Read each candidate's `exact`, `total` and `mae`. An exact match means matching
   token-count deltas on the successful probes, not proof of the model's weights,
   architecture, training data or vendor. Failed probes reduce `total`; compare
   the same successful set before interpreting a ranking.
4. Check a second signal with `stealthprint wrapper`, or use
   `stealthprint tokenizer --tokenizers tok/ --repeats 3` if repeated counts vary.
   Preserve endpoint, model ID, time, probe set and failures with the result.
5. Choose further layers for a specific unanswered question. The
   [layer reference](#layer-reference) and [worked cases](#case-studies) show how
   tokenizer, wrapper, context and modality evidence fit together.

### How to interpret an inconclusive result

- **No candidate matches?** Your tokenizer directory may omit the right vocab;
  a gateway can also alter counting or route requests between backends. Add a
  relevant published candidate and inspect repeat behavior before attributing
  identity.
- **Missing dependencies?** The tokenizer layer requires both `tokenizers` and
  `tiktoken`; use the fingerprint dependency installation above.
- **Does a failed large prompt prove a context limit?** No. The input-length ladder
  stops at the first failure and preserves earlier successful sizes and error details. Rate limits, timeouts and HTTP
  body-size limits can affect it. Report verified successful input sizes and
  failures, rather than inferring a model's architectural maximum.
- **Is survey free or capped in dollars?** `--max-models` limits model count, not
  API spend. For a small, resumable catalog sample use
  `stealthprint survey --max-models 2 --out census.jsonl`; inspect provider pricing
  before running it. Only fully measured entries with the same endpoint, probes, candidates and retry settings are skipped. Failed entries are retried; mismatched or truncated records require a new file or explicit repair.

## Python API

```python
from stealthprint import ChatClient, tokenizer_differential

client = ChatClient(
    model="mystery-model",
    base_url="https://api.example.com/v1",
    api_key="sk-...",
)
result = tokenizer_differential(client, tokenizers_dir="tok")
print(result["ranking"])     # per-candidate exact/mae
print(result["wrapper"])     # gateway template constant per candidate
```

Each layer returns a plain dict with stable English keys — safe for scripts and
long-term comparison. Human-readable output is localized.

## Custom probe sets

```bash
stealthprint tokenizer --probes my_probes.json
```

```json
{
  "base": "You are a helpful assistant. Repeat the following text exactly and add nothing else:\n\n",
  "probes": [["my_probe", "any text that separates candidate tokenizers"]]
}
```

The bundled set (`stealthprint/data/probes.json`) covers 12+ languages: English
pangram, Chinese, Japanese, Korean, Thai, Russian, French, code/indentation,
emoji ZWJ/flags, rare Unicode, digits/floats, punctuation. The differential
`Δ = T(base+probe) − T(base)` cancels the chat-template constant, under the constant-overhead assumption. Local comparisons use the identical contextual delta, `encode(base+probe)-encode(base)`. Matching counts are evidence about the endpoint counting path, not proof of weights.

## Localization

CLI help and output messages support `en` and `zh` (`--lang` or
`STEALTHPRINT_LANG`). Add a language by appending a catalog in
`stealthprint/i18n.py`:

```python
CATALOGS["ja"] = {"cli.tok": "L1 トークナイザ差分 ...", ...}
```

Data keys stay English regardless of display language.

## Layer reference

| Layer | Command | Answers |
|---|---|---|
| L1 tokenizer | `tokenizer` | Which open vocab does this model tokenize like? Hardest evidence; all comparison tokens are local files, zero extra API cost |
| L2 wrapper | `wrapper` | How much fixed chat-template overhead does the gateway add? Same model via different entries may differ; vocab does not |
| L3 context | `context` | Successful input-length ladder (`--max-chars` includes the task), stops on errors; exact ordered needle retrieval |
| L4 errors | `errors` | Serving-stack fingerprints: numeric vs string codes, serde/Java error text, accepted roles, validation style |
| L6 vision | `vision` | Color answers and token counts across image sizes; fixed counts do not identify an encoder. `--repeats N` records outcomes, not a model mixing rate |
| L6 video | `video` | Does the model accept native video (`video_url`) vs unknown `type: video` vs mp4-as-image? |
| L7 catalog | `catalog` | Same-gateway A/B: wrapper offset, special-token delta, `reasoning_effort=none`, one image vs named siblings (`--peers` / `--family`) |
| L1b segmentation | `segment` | The model's own token boundaries: on servers that flush one token per SSE chunk, chunks are tokens (checked via a constant completion_tokens offset); boundary F1 vs local vocabs plus a key-token pattern |
| L4b error leaks | `leaks` | Upstream error text for invalid params: serving framework (SGLang/vLLM), PD disaggregation, Rust serde, vendor API signatures, leaked output/context limits |
| L6b vision grid | `vision-grid` | Image token cost over 7 sizes fitted to `ceil(w/p)*ceil(h/p)+c`; patch size, constant and (no) resizing fingerprint the encoder |
| count check | `count-check` | Does usage behave like a tokenizer: letters cost the same, concatenation adds up, repeats match. On failure (exit 1), L1 and vision counts can neither identify nor exclude a model |
| truncation | `truncation` | Token boundaries read from where `max_tokens` cuts an echo, so it works when usage is untrusted. A tokenizer passes only if every cut is a boundary and none is over budget. Picks the lowest accepted `reasoning_effort` and widens the budget while thinking eats it. A pass is not unique proof: another tokenizer may split these texts the same way |
| profiles | `profile` / `match` | Run the count check+L1+L1b+L4b+L6b into `fingerprints/<model>.json`, adding truncation when counts are untrusted (`--with-truncation` forces it). The profile is saved after every layer; a file that already exists is replaced only when the run finishes, with progress kept in `<out>.partial` until then. `match` compares offline against the library (see [fingerprints/README.md](https://github.com/majiayu000/stealthprint/blob/main/fingerprints/README.md))  Exits 0 on a match, 3 on no match, 4 on insufficient evidence; a `--library` directory that does not exist is an error (exit 1). |
| sentinel | `sentinel` | Re-measure a stored profile cheaply (about 25 requests): `unchanged`, `changed` (exit 1) or `unverifiable`. A run that fails is recorded as `error` and exits 2, so exit 1 always means a change. Schedule it yourself, e.g. with cron and `--out sentinel.jsonl`; each run spends quota |

Self-identification ("who are you"), prompt injection, censorship probes and
emoji density are deliberately **not** implemented as layers — for stealth
models, self-descriptions are frequently bait. See the case study for why.

### OpenCode Zen free tier / Go plan access (2026-11)

The October `--shell opencode-free` recipe no longer works: the free tier now serves
only bun-originated requests carrying the real opencode system prompt and tools
(Python/curl replays of identical bytes get 429 `FreeUsageLimitError`); the Go line
answers non-bun clients with Cloudflare 1010 and requires `x-opencode-session`. Use the
local relay instead:

```bash
python3 -I scripts/opencode_capture.py --model opencode/<free-model> --out envelope.json  # capture; drops Authorization and local identity
bun scripts/opencode_relay.mjs free envelope.json 8898      # free tier; key read from opencode auth.json at runtime
bun scripts/opencode_relay.mjs go 8897                      # Go plan (MIN_TOKENS=16 for GPT lines)
stealthprint --base-url http://127.0.0.1:8898/v1 --model <free-model> --api-key x profile --out fingerprints/<free-model>.json
```

The relay holds your key, so it serves local programs only: a request with an `Origin`
header, a `Host` other than `127.0.0.1` / `localhost`, or a POST that is not
`application/json` is refused, which keeps a web page open in your browser from spending
the key. Any other program on the machine can still use it while it runs; stop it when done.

Every replayed free-tier request resends the envelope, so `opencode_capture.py` removes
rule files such as `~/.claude/CLAUDE.md`, the working directory, home path, user and host
names and the skill list unless `--raw` is given. Read the envelope before use: this covers
known patterns only. Capture through a Chat Completions model and pass the target model in
each request; a model served through `/responses` is not captured directly.

## Fetching comparison tokenizers

```bash
./fetch_tokenizers.sh            # downloads the 48 pinned candidates in tokenizers.lock into tok/
```

Downloads freeze the resolved revision and SHA-256 in `tok/sources.lock`; failures preserve existing files and return a nonzero exit status. Gated or non-JSON candidates are reported as unavailable, not silently substituted. A directory that already has a `sources.lock` keeps its own revisions; the script says so where they differ from `tokenizers.lock` and never rewrites an existing pin. A new directory gets the pinned revisions, so to investigate a newer revision, delete that candidate's entry from `tokenizers.lock` and fetch into a new directory: the run resolves the current revision and adds it back to `tokenizers.lock`.

Candidates are just files in a directory — drop in any `tokenizer.json` to add
a suspect (e.g. `tok/mynewmodel.json`). The fetch script includes Mistral-Nemo's
published `tokenizer.json`, checked against its Tekken file on bundled probes;
tiktoken's `o200k_base` and `cl100k_base`
are included automatically. Vendors that publish only `tiktoken.model` (e.g.
Moonshot Kimi) can be built with tiktoken directly — see the reproduce
section of the space-bunny case.

## Case studies

Worked cases and an unresolved investigation, with measurement details:

- **cat-jam-free → Qwen family** (2026-10-13): pure Qwen3 vocab (24/24 plus
  special-token adjudication against mimo/dots), 1M-class context (842K needle
  ladder 5/5), week-level cutoff [2025-07-11, 07-22], +509 large template;
  likely a qwen3-max-class flagship (medium confidence).
  [中文](https://github.com/majiayu000/stealthprint/blob/main/docs/case-cat-jam.zh-CN.md)
- **deepseek-v4.1-flash integrity check** (2026-10-15, two gateways):
  named-model anti-impersonation/anti-downgrade — vocab 24/24, commandcode
  line 1,028,571-token needle at full window; dual-method quantization
  verdict (logprob A/B median 9.5e-7 / 30-probe consistency 23/30); the
  `fast` variant is the same weights on a higher-throughput deployment.
  [中文](https://github.com/majiayu000/stealthprint/blob/main/docs/case-deepseek-v41-flash.zh-CN.md)
- **space-bunny-free → MiniMax** (2026-09-24): 24/24 vocab (Kimi 13/24, GLM
  7/24), same-gateway delta identity with `minimax-m3`/`m2.5`, successful input ≥1M, usual +143 residual with an archived +157 outlier, color recognition samples and stable counts in the tested repeats. Exact generation, visual architecture and pool composition remain unverified.
  [docs/case-space-bunny.md](https://github.com/majiayu000/stealthprint/blob/main/docs/case-space-bunny.md) ·
  [中文](https://github.com/majiayu000/stealthprint/blob/main/docs/case-space-bunny.zh-CN.md)
- **omen-alpha → evidence supports GLM-5.3-Flash class** (2026-09-04): GLM-5 vocab 24/24, ~1M
  context, Flash-class image+video, +24 stealth wrapper vs named
  `glm-5.3-flash`, Rust serving stack.
  [docs/case-omen-alpha.md](https://github.com/majiayu000/stealthprint/blob/main/docs/case-omen-alpha.md) ·
  [中文](https://github.com/majiayu000/stealthprint/blob/main/docs/case-omen-alpha.zh-CN.md)
- **union-alpha → Unbiased Pareto** (2026-09-16): OpenRouter free preview
  unmasked at EOL by its own 404; successor fingerprint-continuous
  (B-channel delta pairs exact), billing counter masquerading as an
  unproducible mystery counter.
  [docs/case-union-alpha.md](https://github.com/majiayu000/stealthprint/blob/main/docs/case-union-alpha.md) ·
  [中文](https://github.com/majiayu000/stealthprint/blob/main/docs/case-union-alpha.zh-CN.md)

- **pixel-canary — identity unresolved** (2026-09-26): candidate-tokenizer and named-model comparisons did not establish identity. See the [Chinese investigation and measurement links](https://github.com/majiayu000/stealthprint/blob/main/docs/case-pixel-canary.zh-CN.md) for limits and unsuccessful comparisons.

## License

MIT

## Measurement contracts

- OpenAI chat supports all probes. `--transport anthropic` supports only `tokenizer` and `wrapper` text counting; cached input tokens are included. Unsupported probes fail before requests.
- Repeated tokenizer sampling is interleaved and sequential. Varying counts or failures retain observations without ranking; independent modes are never treated as a paired backend.
- `wrapper` samples counts; a template residual needs an explicitly chosen local tokenizer. `echo` compares the exact visible response, including whitespace; offsets are not inferred hidden reasoning.
- `errors` has no huge-output probe. `context` stops on the first failure and does not then send a large needle request. Successful input size is a lower bound, not an architectural limit.
- To replay a completed L1 measurement offline, pass the saved `probes`, `base_api_prompt_tokens` and `api_delta` to `tokenizer_differential(None, ..., base_api=..., api_delta=...)` with the same candidate files.
- Survey output now binds rows to an experiment. Old/unscoped records are rejected; use a new output file. There is no automatic migration.

Issue #9 was closed on 2026-09-29 with its vocabulary additions merged. The official gated-template comparisons and live reasoning-toggle experiments were not completed and are not planned for the retired preview; see the [closing comment](https://github.com/majiayu000/stealthprint/issues/9#issuecomment-5889595968).
