# Sample report

This folder holds the output of an actual `--mock` run, produced with:

```
python3 -m promptevals run suites/google_ads_headlines.json --mock --out examples/sample-report
```

The three generated files were then renamed to `google-ads-headlines-mock.md`, `.json` and `.html`.

Read this before drawing conclusions:

- Outputs come from a deterministic fake model, not Claude.
- Costs and latency are simulated. No API calls were made.
- The A vs B result shows the pipeline working. It says nothing about how real prompts perform.
