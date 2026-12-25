# marketing-prompt-evals

## What it is

`promptevals` is a command-line tool that tests marketing AI prompts before you rely on them. You write a small file listing your prompt versions, a few realistic test cases (products, keywords, offers) and the rules the output must follow. The tool runs every prompt on every case, checks each output against your rules, and produces a report you can read in a browser. It ships with three example suites: Google Ads headlines, meta descriptions and email subject lines.

## Why evals matter

Marketing teams often paste a prompt into an AI tool, glance at one answer and trust the rest. "Evals" is the practice AI product teams use instead: run the prompt against a fixed set of cases and automatic checks before shipping it. That catches:

- length-limit violations (a 38-character Google Ads headline when the limit is 30)
- banned claims and words ("best", "guaranteed", "free")
- off-brand tone
- regressions, where editing a prompt fixes one case and quietly breaks another

Re-run the same suite after every prompt change and you can see whether the change helped.

## Quickstart (mock mode: no key, no SDK)

```
git clone <this repo>
cd marketing-prompt-evals
python3 -m promptevals run suites/google_ads_headlines.json --mock
```

Needs Python 3.9+. Nothing to install. Reports (Markdown, JSON, HTML, plus a `.jsonl` file with one line per sample) are written to `reports/`; use `--out DIR` to change that.

Real console output from this exact command (see `examples/sample-report/`; the `wrote ...` file lines are omitted here):

```
MOCK RUN — outputs from a deterministic fake model, not Claude; costs/latency simulated
Suite: Google Ads headlines - Brightpaw | model: claude-opus-5-5 | judge: claude-opus-5-5 | samples/case: 3
Prompt  Pass   Rate (95% CI)  Judge  p50ms  Cost     Err  Refused  Trunc  Fallback
A       0/15   0% (0%–20%)    3.27   677    $0.0265  0    0        0      0
B       11/15  73% (48%–89%)  4.73   537    $0.0286  0    0        0      0
A vs B: delta +73 pts; (mock) winner: B — 95% intervals do not overlap; 5 cases; per case: A better in 0, B better in 5, same in 0
Note: With small sample counts, differences may be noise. Pass rates come with 95% Wilson intervals. A version only wins when it has at least 10 samples per version, at least 5 distinct cases AND the 95% intervals do not overlap; otherwise the result is 'inconclusive'. Samples of the same case are not independent, so the interval is optimistic (too narrow).
Costs are mock estimate (simulated tokens, no API calls made).
Note: Judge model is the same family as the candidate model: self-preference bias is possible. Use --judge-model with a different model for real runs.
```

A saved copy of the full report is in [`examples/sample-report/`](examples/sample-report/) (`google-ads-headlines-mock.md`, `.json`, `.html`). It comes from a fake model, so it demonstrates the report format, not real prompt quality.

Other commands:

```
python3 -m promptevals validate suites/meta_descriptions.json   # check a suite file
python3 -m promptevals list-checks                              # list check types
```

## Real mode (Claude API)

```
pip install anthropic
```

Credentials, either way:

1. Run `ant auth login` first. It signs you in through the Claude Console in your browser; there is no key to create.
2. Or set the `ANTHROPIC_API_KEY` environment variable.

The tool never prints or stores the key.

```
python3 -m promptevals run suites/google_ads_headlines.json
```

- Before any call it shows the number of API calls and a cost ceiling (assuming every call uses the maximum output tokens), then asks you to confirm. Add `--yes` to skip the prompt, for example in CI.
- Default model is `claude-opus-5-5` at effort `low`. Override with `--model` and `--effort` (`low`, `medium`, `high`, `xhigh`, `max`), or set them in the suite.
- Server-side refusal fallback is on by default. Use `--no-fallback` to turn it off.
- `--judge-model MODEL` picks the model for `llm_judge` checks (defaults to the suite's `judge_model`, else the candidate model).
- `--fail-under 0.8` (a value from 0 to 1) exits with code 1 if any prompt's pass rate is below 80%: the gate applies to EVERY prompt. A regressed candidate therefore fails CI even when the baseline is fine, and a weak baseline fails it too. To gate on one prompt only, add `--fail-under-prompt NAME`.
- Exit codes: `0` ok, `1` `--fail-under` not met, `2` invalid input (bad suite, flags, missing SDK, confirmation declined), `3` API or run errors (authentication failure aborts the run at the first call; every sample errored; every judge call failed; an unexpected internal error; Ctrl-C).
- Partial results: each finished sample is appended to a `.jsonl` file in the output directory as it completes. On Ctrl-C or an authentication abort the tool writes partial reports (marked PARTIAL) for the samples completed so far, then exits 3. Report files are created exclusively and never overwritten; a `-2`, `-3` suffix is used if a name is taken.
- A sample also fails if the output was truncated (`stop_reason` `max_tokens`) or is empty; the report shows an `output_ok` entry with the reason. Thinking tokens count toward `max_tokens`, so the default is 4000. The judge has its own `judge_max_tokens` (default 4000) and `judge_effort` (default `low`, or `--judge-effort`).
- Judge bias: by default the judge is the same model as the candidate, which risks self-preference bias. The note appears only when the suite has an `llm_judge` check and the judge is the same model family as the candidate (a trailing date suffix such as `-20261105` is ignored). For real runs pass `--judge-model` with a different model.
- Judge limits: each output gets a single judge sample (no repeated judging, so the score is noisy), and there is no calibration set comparing the judge with human ratings. Treat judge scores as a rough signal and read the reasons.
- Samples that end with any `stop_reason` other than `end_turn` or `stop_sequence` (for example `pause_turn` or `model_context_window_exceeded`) are incomplete and count as errored samples. Refused samples skip all checks and are counted in the Refused column; the judge is also skipped when the candidate output was truncated.
- Fallback: when the server-side fallback serves a request, the sample is marked FALLBACK and counted in the summary. Cost uses the serving model's price for the usage reported; declined attempts are not itemized separately, so treat costs as estimates.
- Other flags: `--samples N`, `--prompt A` (run one version), `--format md,json,html`, `--price-in` / `--price-out` (override prices per 1M tokens).

## Writing your own suite

A suite is a JSON file (YAML works only if you `pip install pyyaml`). Copy one from `suites/` and edit it.

```json
{
  "name": "Email subject lines - My Brand",
  "model": "claude-opus-5-5",
  "samples": 3,
  "system": "You write email subject lines for My Brand.",
  "prompts": {
    "A": "Write a subject line for {offer}.",
    "B": "Write ONE subject line for {offer}, max 50 characters, including '{keyword}'. No exclamation marks."
  },
  "checks": [
    {"type": "max_chars", "value": 50},
    {"type": "banned_words", "value": ["best", "free", "guarantee"]}
  ],
  "cases": [
    {"id": "sale", "vars": {"offer": "a 20% off boot sale", "keyword": "boots"}}
  ]
}
```

- `prompts`: one or more named versions. Use `{name}` for variables; other braces are left alone.
- `cases`: each has an `id` and `vars` filled into the prompts. A case can add its own `checks`.
- `checks`: apply to every case. Check `value`s may use `{var}` placeholders.
- Model output is trimmed, and surrounding quotes are removed (only when the text has no other quote of the same kind inside), before checks run. The raw text is kept in the JSON report.
- Run `validate` to catch mistakes. At least one check is required. Unknown keys (top level, case or check) are reported with a "did you mean" suggestion. Suite files may start with a UTF-8 BOM.

| Check type | What it means |
|---|---|
| `max_chars` | Output is at most `value` characters, counted in Unicode code points after NFC normalisation (not grapheme clusters: an emoji with modifiers counts as several). |
| `min_chars` | Output is at least `value` characters (same counting). |
| `max_words` | Output has at most `value` words (split on spaces). |
| `min_words` | Output has at least `value` words. |
| `must_contain` | Output includes the text (or all texts in a list). Not case sensitive unless `case_sensitive: true`. |
| `must_not_contain` | Output includes none of the texts, even inside longer words. |
| `banned_words` | Output includes none of the words or phrases. Matching is case-insensitive, on whole words or phrases only ("free" does not match "freedom"), and Unicode-normalised (NFC). A hyphen counts as a word boundary, so "free" does match inside "Grain-Free" and "free-range". To permit specific compounds, list them in `allow`, e.g. `{"type": "banned_words", "value": ["free"], "allow": ["grain-free"]}`. Allowed phrases are removed before checking, so a separate "free shipping" in the same text is still caught. |
| `regex` | A pattern must match (or must not, with `should_match: false`). Field: `pattern`. |
| `reading_level` | Approximate school grade level is at most `max_grade` and/or at least `min_grade`. |
| `json_schema` | Output is valid JSON matching a simple schema (field: `schema`). Supported keywords: `type`, `enum`, `minLength`, `maxLength`, `minimum`, `maximum`, `required`, `properties`, `additionalProperties`, `items`, `minItems`, `maxItems` (annotations `title`, `description`, `default`, `examples`, `$schema`, `$comment` are accepted and ignored). Any other keyword (`pattern`, `oneOf`, `anyOf`, `allOf`, `$ref`, `format`, `if`/`then`, ...) is rejected by `validate`. |
| `llm_judge` | A second model scores the output 1-5 against your `rubric`; passes at `pass_threshold` (default 4). |

## Reading the report

- **Pass rate**: the share of samples that pass every check. An API error counts as a failure. The Err column counts errored samples plus failed judge calls.
- **95% interval (Wilson)**: the range the true pass rate plausibly lies in. With few samples it is wide: 11 of 15 is 73%, but the interval runs from 48% to 89%. Two prompt versions that differ by a few points on a handful of samples may just be noise.
- **Per-check and per-case tables**: show which rule or which test case is failing, and for two versions, the difference (B minus A).
- **Judge score**: 1-5 for `llm_judge` checks, with the judge's reason for each score. The exact judge prompt is printed in the report so you can audit it.
- **Latency**: p50, p95 and mean response time in milliseconds.
- **Cost**: always labelled an estimate. Prices come from "Anthropic claude-api skill price table, cached 2026-11-03".
- **A/B verdict** (two versions; with three or more prompts the tool prints "comparison shown only for 2 prompts"):
  - `tie`: identical pass counts.
  - `inconclusive (too few cases)`: pass counts differ but the suite has fewer than 5 distinct cases.
  - `inconclusive`: fewer than 10 samples per version, or the 95% intervals overlap.
  - winner: the better version, declared only with 5+ distinct cases, 10+ samples per version and non-overlapping intervals. The verdict shows the case count and, per case, how many cases each version won.
  - Caveat: samples of the same case are not independent (same inputs, similar outputs), so the Wilson interval treats them as more information than they are and is optimistic (too narrow). More distinct cases help more than more samples per case.

## Limitations

- The mock model is a deterministic fake that reacts to explicit constraints in the prompt (length limits, keyword, banned words). Its A/B results demonstrate the pipeline, not real prompt quality. Every mock report is bannered as such.
- Reading level is an approximate Flesch-Kincaid grade (vowel-group syllable counting). Use it as a rough guide.
- LLM judges can be wrong: one judge sample per output, no calibration set. Spot-check the reasons in the report.
- The automated tests use a fake client; real mode was checked only by the two small real runs described below. Run a small suite first and review the output yourself.

## Why Python

- The core uses only the standard library, so marketers need no installs to try mock mode.
- The official `anthropic` SDK is optional and imported only for real runs.
- One file per concern (checks, judge, models, pricing, report, runner, suite), so it is easy to read and change.
- Python is common in marketing analytics teams, so someone nearby can maintain it.

## Running the tests

```
python3 -m unittest discover -s tests -v
```

138 tests, standard library only; they pass on Python 3.9 and 3.14.

## More

- Product thinking and roadmap: [`docs/product-notes.md`](docs/product-notes.md)
- Sample output: [`examples/sample-report/`](examples/sample-report/)

## License

MIT. See [`LICENSE`](LICENSE).

## Real-model runs (25 Dec 2026)

Two real runs on the same suite: a small first run (2 samples per case, below) and a larger one (5 samples per case, further down). The larger run is the one to trust; the first run's 4/10 result for Prompt B was inconclusive and is kept only for the record.

### First run, 2 samples per case

Suite `suites/google_ads_headlines.json`, 5 cases x 2 samples x 2 prompts = 20 candidate calls plus 20 judge calls (40 total), `claude-sonnet-5-5` as candidate and judge (self-preference bias possible). Prompt A: 0/10 passed (0%, 95% CI 0-28%), judge mean 2.60. Prompt B: 4/10 passed (40%, CI 17-69%), judge mean 3.90. A vs B: inconclusive (intervals overlap). Biggest check gaps: max 30 characters, A 3/10 vs B 9/10; brand-voice judge pass, A 0/10 vs B 6/10. 0 errors, 0 refusals, 0 truncations. Cost figures in the report are estimates from CLI token counts, not billed. Files: `examples/real-run-2026-12-25/`.

How it was run: through the Claude Code CLI (`claude -p`, Sonnet, Claude Code's system prompt replaced, tools disabled), using a local stand-in for the `anthropic` package, not the Anthropic API directly. Effort, structured output and server-side settings were not applied. The CLI's organization settings injected a memory-file instruction in a first attempt, so the stand-in appends a note telling the model to ignore it; that attempt was discarded and the run repeated. This is one small run: it shows real behaviour, not a benchmark.

### Larger run, 5 samples per case (25 Dec 2026)

Same suite, model, judge and settings (`claude-sonnet-5-5` as candidate and judge, effort `low`), but 5 cases x 5 samples x 2 prompts = 25 samples per prompt. 100 calls in total: 50 candidate plus 50 judge. 0 errors, 0 refusals, 0 truncations. Run through the same Claude Code CLI stand-in as above. Cost figures are estimates, not billed.

| Prompt | Passed | Pass rate (95% Wilson CI) | Judge mean |
|---|---|---|---|
| A | 0/25 | 0% (0-13%) | 2.84 |
| B | 18/25 | 72% (52-86%) | 4.16 |

Verdict: B beats A. The tool reports B as the winner (intervals do not overlap, B better in 5 of 5 cases, delta +72 points). Samples of the same case are not independent, so the intervals are optimistic. The same model judges its own output.

Per-check pass rates (A vs B, 25 samples each):

| Check | A | B |
|---|---|---|
| max 30 characters | 4/25 (16%) | 22/25 (88%) |
| min 10 characters | 25/25 | 25/25 |
| contains the keyword | 22/25 (88%) | 25/25 (100%) |
| no "!" | 25/25 | 25/25 |
| banned words | 20/25 (80%) | 23/25 (92%) |
| single line | 25/25 | 25/25 |
| judge: brand voice | 1/25 (4%) | 21/25 (84%) |
| max 6 words (leash case only, 5 samples) | 5/5 | 5/5 |

Banned-word failures: 7 (A 5, B 2), all on the puppy-food case and all from "free" matching inside "Grain-Free" (the hyphen counts as a word boundary). These are false positives: "grain-free" is a product attribute, not a free offer. The suite has no `allow` entry for it, so they were left as measured and the pass rates above were not recomputed. B's pass rate by case: dog-bed 5/5, cat-tree 5/5, chew-toys 4/5, puppy-food 3/5, leash 1/5. Files: `examples/real-run-2026-12-25-n5/`. The earlier 2-sample run above is kept unchanged.
