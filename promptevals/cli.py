"""Command line interface: promptevals run | validate | list-checks."""
import argparse
import sys

from . import __version__, checks, pricing, report
from .models import ClaudeModel, MockModel, SDKMissing, estimate_tokens
from .runner import AuthAbort, run_suite
from .suite import EFFORTS, SuiteError, load_suite
from .templating import render


def _build_parser():
    p = argparse.ArgumentParser(prog="promptevals",
                                description="Evaluate marketing prompts (ad copy, meta descriptions, subject lines).")
    p.add_argument("--version", action="version", version="promptevals " + __version__)
    sub = p.add_subparsers(dest="command")

    r = sub.add_parser("run", help="run a suite")
    r.add_argument("suite")
    r.add_argument("--mock", action="store_true", help="use the deterministic fake model (no API, no key)")
    r.add_argument("--samples", type=int, help="samples per case (overrides suite)")
    r.add_argument("--prompt", help="run only this prompt version (e.g. A or B)")
    r.add_argument("--out", default="reports/", help="output directory (default reports/)")
    r.add_argument("--format", default="md,json,html", help="comma list of md,json,html")
    r.add_argument("--judge-model", help="model id for llm_judge checks")
    r.add_argument("--model", help="candidate model id (overrides suite)")
    r.add_argument("--effort", choices=EFFORTS, help="effort level (overrides suite; default low)")
    r.add_argument("--no-fallback", action="store_true", help="disable server-side refusal fallback")
    r.add_argument("--judge-effort", choices=EFFORTS, help="effort for judge calls (default: suite judge_effort or low)")
    r.add_argument("--fail-under", type=float, metavar="X", help="exit 1 if best pass rate < X (0-1)")
    r.add_argument("--seed", type=int, default=0, help="seed for the mock model")
    r.add_argument("--yes", action="store_true", help="skip the real-mode confirmation prompt")
    r.add_argument("--price-in", type=float, help="override input price per 1M tokens")
    r.add_argument("--price-out", type=float, help="override output price per 1M tokens")

    v = sub.add_parser("validate", help="validate a suite file")
    v.add_argument("suite")
    sub.add_parser("list-checks", help="list available check types")
    return p


def _estimate_ceiling(suite, prompt_names, samples, model, judge_model, max_tokens, pin, pout):
    """Return (api_calls, ceiling_cost_or_None). Ceiling assumes every call emits max_tokens."""
    calls, total, unknown = 0, 0.0, False
    for pname in prompt_names:
        for case in suite.cases:
            specs = suite.case_checks(case)
            judges = [s for s in specs if s["type"] == "llm_judge"]
            try:
                prompt = render(suite.prompts[pname], case["vars"])
            except Exception:
                prompt = suite.prompts[pname]
            tin = estimate_tokens(suite.system + prompt)
            c = pricing.cost(model, tin, max_tokens, price_in=pin, price_out=pout)
            jc = pricing.cost(judge_model, tin + estimate_tokens(prompt) + 300, max_tokens,
                              price_in=pin, price_out=pout)
            calls += samples * (1 + len(judges))
            if c is None or (judges and jc is None):
                unknown = True
            else:
                total += samples * (c + len(judges) * (jc or 0.0))
    return calls, (None if unknown else total)


def _print_summary(results, paths):
    m = results["meta"]
    if m["mock"]:
        print(report.MOCK_BANNER)
    print("Suite: %s | model: %s | judge: %s | samples/case: %d" % (
        m["suite"], m["model"], m["judge_model"], m["samples"]))
    head = ["Prompt", "Pass", "Rate (95% CI)", "Judge", "p50ms", "Cost", "Err", "Trunc", "Fallback"]
    rows = []
    for pn in m["prompts"]:
        a = results["aggregates"][pn]
        rows.append([pn, "%d/%d" % (a["passed"], a["n"]), report.rate_ci(a),
                     "n/a" if a["judge_mean"] is None else "%.2f" % a["judge_mean"],
                     report.ms(a["latency_ms"]["p50"]), report.money(a["cost_total"]), str(a["errors"]),
                     str(a["truncated"]), str(a["fallbacks"])])
    widths = [max(len(str(x)) for x in col) for col in zip(head, *rows)]
    fmt = "  ".join("{:<%d}" % w for w in widths)
    print(fmt.format(*head))
    for r in rows:
        print(fmt.format(*r))
    cmp_ = results["comparison"]
    if cmp_:
        print("%s vs %s: delta %+.0f pts; %s" % (cmp_["a"], cmp_["b"], cmp_["delta_pass_rate"] * 100,
                                               report._verdict_text(cmp_)))
        print("Note: " + cmp_["note"])
    print("Costs are %s." % m["cost_label"])
    if m.get("judge_note"):
        print("Note: " + m["judge_note"])
    for fmt_name, path in paths.items():
        print("wrote %s" % path)


def cmd_run(args):
    try:
        suite = load_suite(args.suite)
    except SuiteError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    if args.fail_under is not None and not 0.0 <= args.fail_under <= 1.0:
        print("error: --fail-under must be between 0 and 1 (e.g. 0.8)", file=sys.stderr)
        return 2
    formats = [f.strip() for f in args.format.split(",") if f.strip()]
    bad = [f for f in formats if f not in ("md", "json", "html")]
    if bad or not formats:
        print("error: --format must be a comma list of md,json,html", file=sys.stderr)
        return 2
    if args.prompt:
        if args.prompt not in suite.prompts:
            print("error: prompt %r not in suite (have: %s)" % (args.prompt, ", ".join(suite.prompts)),
                  file=sys.stderr)
            return 2
        names = [args.prompt]
    else:
        names = list(suite.prompts)
    samples = args.samples if args.samples is not None else suite.samples
    if samples < 1:
        print("error: --samples must be >= 1", file=sys.stderr)
        return 2
    model = args.model or suite.model
    effort = args.effort or suite.effort
    judge_model = args.judge_model or suite.judge_model or model
    judge_effort = args.judge_effort or suite.judge_effort

    if args.mock:
        client, judge_client = MockModel(model, args.seed), MockModel(judge_model, args.seed)
    else:
        if not ClaudeModel.sdk_available():
            print("pip install anthropic (or use --mock)", file=sys.stderr)
            return 2
        client = ClaudeModel(model, fallback=not args.no_fallback)
        judge_client = ClaudeModel(judge_model, fallback=not args.no_fallback)
        calls, ceiling = _estimate_ceiling(suite, names, samples, model, judge_model,
                                           suite.max_tokens, args.price_in, args.price_out)
        print("About to make %d API calls (%s%s)." % (calls, model,
              ", judge " + judge_model if judge_model != model else ""))
        print("Rough cost ceiling estimate (if every call used the full %d output tokens): %s" % (
            suite.max_tokens, "unknown price" if ceiling is None else "$%.2f" % ceiling))
        if not args.yes:
            if not sys.stdin.isatty():
                print("error: not a TTY and --yes not given; aborting.", file=sys.stderr)
                return 2
            if input("Proceed? [y/N] ").strip().lower() not in ("y", "yes"):
                print("aborted.")
                return 1

    try:
        results = run_suite(suite, client, judge_client, prompt_names=names, samples=samples,
                            effort=effort, max_tokens=suite.max_tokens, model_name=model,
                            judge_model_name=judge_model, mock=args.mock,
                            price_in=args.price_in, price_out=args.price_out,
                            judge_max_tokens=suite.judge_max_tokens, judge_effort=judge_effort)
    except SDKMissing as e:
        print(str(e), file=sys.stderr)
        return 2
    except AuthAbort as e:
        print("error: %s (run aborted after the first authentication error)" % e, file=sys.stderr)
        return 3
    paths = report.write_reports(results, args.out, formats)
    _print_summary(results, paths)
    total = sum(a["n"] for a in results["aggregates"].values())
    if total and sum(a["errors"] for a in results["aggregates"].values()) == total:
        print("error: every sample errored (see report).", file=sys.stderr)
        return 3
    if args.fail_under is not None:
        best = max(results["aggregates"][n]["pass_rate"] for n in names)
        if best < args.fail_under:
            print("FAIL: best pass rate %.0f%% is below --fail-under %.0f%%" % (
                best * 100, args.fail_under * 100), file=sys.stderr)
            return 1
    return 0


def cmd_validate(args):
    try:
        suite = load_suite(args.suite)
    except SuiteError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    print("OK: %s (%d prompts, %d cases, %d suite-level checks)" % (
        suite.name, len(suite.prompts), len(suite.cases), len(suite.checks)))
    return 0


def cmd_list_checks(_args):
    for name, desc in checks.CHECK_TYPES.items():
        print("%-17s %s" % (name, desc))
    return 0


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    return {"run": cmd_run, "validate": cmd_validate, "list-checks": cmd_list_checks}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
