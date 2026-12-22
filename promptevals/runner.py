"""Run a suite and aggregate results."""
import math

from .models import AUTH_MESSAGE

from . import checks as checks_mod
from . import judge as judge_mod
from . import pricing
from .templating import TemplateError, render


def wilson_interval(passed, n, z=1.96):
    """95% Wilson score interval for a proportion. Returns (low, high) or None if n == 0."""
    if n <= 0:
        return None
    p = passed / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def percentile(values, pct):
    """Linear-interpolated percentile (pct 0-100). None for empty input."""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    k = (len(s) - 1) * pct / 100.0
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    return float(s[lo] + (s[hi] - s[lo]) * (k - lo))


class AuthAbort(Exception):
    """Raised when the API rejects credentials: no point continuing the run."""


def _cost_of(model, res, price_in, price_out):
    return pricing.cost(model, res["input_tokens"], res["output_tokens"],
                        res.get("cache_creation_tokens", 0), res.get("cache_read_tokens", 0),
                        price_in, price_out)


def _sum_costs(costs):
    if any(c is None for c in costs):
        return None
    return sum(costs)


def run_sample(suite, client, judge_client, prompt_name, case, sample_index, *,
               max_tokens, effort, price_in=None, price_out=None, requested_model=None,
               judge_max_tokens=4000, judge_effort="low"):
    variables = case["vars"]
    rec = {"prompt": prompt_name, "case_id": case["id"], "sample": sample_index}
    try:
        rendered = render(suite.prompts[prompt_name], variables)
        system = render(suite.system, variables) if suite.system else ""
    except TemplateError as e:
        rec.update({"error": str(e), "checks": [], "passed": False, "cost": None})
        return rec
    rec["rendered_prompt"] = rendered
    res = client.generate(system, rendered, sample_index=sample_index,
                          max_tokens=max_tokens, effort=effort)
    model_used = res.model or requested_model
    cand = {
        "model": model_used, "input_tokens": res.input_tokens, "output_tokens": res.output_tokens,
        "cache_creation_tokens": res.cache_creation_tokens, "cache_read_tokens": res.cache_read_tokens,
        "latency_ms": res.latency_ms, "stop_reason": res.stop_reason, "mock": res.mock,
    }
    cand["cost"] = _cost_of(model_used, cand, price_in, price_out)
    rec["candidate"] = cand
    rec["fallback_used"] = bool(res.fallback_used)
    rec["served_model"] = res.served_model or res.model
    rec["truncated"] = res.truncated
    rec["refusal"] = res.refusal
    rec["note"] = res.detail
    rec["raw_output"] = res.text
    if res.error:
        rec.update({"error": res.error, "output": "", "checks": [], "passed": False,
                    "cost": cand["cost"]})
        return rec
    rec["error"] = None
    output = checks_mod.normalize_output(res.text)
    rec["output"] = output
    specs = suite.case_checks(case)
    results, judge_costs = [], []
    skip_reason = None
    if res.refusal:
        skip_reason = "refused"
    elif not output:
        skip_reason = "empty"
    for spec in specs:
        if spec["type"] == "llm_judge":
            label = checks_mod.check_label(spec)
            if skip_reason:
                results.append({"type": "llm_judge", "label": label, "passed": False,
                                "detail": "skipped: candidate output %s" % skip_reason})
                continue
            try:
                spec_r = dict(spec, rubric=render(spec["rubric"], variables))
            except TemplateError as e:
                results.append({"type": "llm_judge", "label": label, "passed": False,
                                "detail": "template error in rubric: %s" % e})
                continue
            out = judge_mod.judge(judge_client, spec_r, rendered, output, variables=variables,
                                  check_specs=specs, max_tokens=judge_max_tokens, effort=judge_effort)
            out.update({"type": "llm_judge", "label": label})
            j = out["judge"]
            j["cost"] = _cost_of(j["model"] or judge_client.model, j, price_in, price_out)
            judge_costs.append(j["cost"])
            results.append(out)
        else:
            results.append(checks_mod.run_check(spec, output, variables))
    if res.truncated:
        results.insert(0, {"type": "output_ok", "label": "output_ok", "passed": False,
                           "detail": "truncated at max_tokens"})
    elif not output and not res.refusal:
        results.insert(0, {"type": "output_ok", "label": "output_ok", "passed": False,
                           "detail": "empty output"})
    rec["checks"] = results
    rec["passed"] = all(c["passed"] for c in results) and not res.refusal
    rec["cost"] = _sum_costs([cand["cost"]] + judge_costs)
    return rec


def run_suite(suite, client, judge_client, *, prompt_names, samples, effort, max_tokens,
              model_name, judge_model_name, mock, price_in=None, price_out=None, progress=None,
              judge_max_tokens=4000, judge_effort="low"):
    records = []
    total = len(prompt_names) * len(suite.cases) * samples
    done = 0
    for pname in prompt_names:
        for case in suite.cases:
            for i in range(samples):
                records.append(run_sample(suite, client, judge_client, pname, case, i,
                                          max_tokens=max_tokens, effort=effort,
                                          price_in=price_in, price_out=price_out,
                                          requested_model=model_name,
                                          judge_max_tokens=judge_max_tokens, judge_effort=judge_effort))
                _abort_on_auth(records[-1])
                done += 1
                if progress:
                    progress(done, total)
    aggregates = {p: aggregate([r for r in records if r["prompt"] == p]) for p in prompt_names}
    comparison = None
    if len(prompt_names) == 2:
        comparison = compare(aggregates, prompt_names[0], prompt_names[1])
        comparison["mock"] = bool(mock)
    return {
        "meta": {
            "suite": suite.name, "description": suite.description, "mock": mock,
            "model": model_name, "judge_model": judge_model_name, "effort": effort,
            "max_tokens": max_tokens, "judge_max_tokens": judge_max_tokens,
            "judge_effort": judge_effort, "samples": samples, "prompts": list(prompt_names),
            "cases": [c["id"] for c in suite.cases],
            "price_source": pricing.PRICE_SOURCE,
            "price_override": {"input": price_in, "output": price_out}
            if (price_in is not None or price_out is not None) else None,
            "judge_note": ("Judge model is the same as the candidate model: self-preference bias is possible. "
                           "Use --judge-model with a different model for real runs."
                           if judge_model_name == model_name else None),
            "cost_label": ("mock estimate (simulated tokens, no API calls made)" if mock else "estimate"),
        },
        "judge_template": judge_mod.JUDGE_TEMPLATE,
        "samples": records,
        "aggregates": aggregates,
        "comparison": comparison,
    }


def _abort_on_auth(rec):
    errs = [rec.get("error") or ""]
    errs += [(c.get("judge") or {}).get("error") or "" for c in rec.get("checks", [])]
    if any(e.startswith("No valid credentials") for e in errs):
        raise AuthAbort(AUTH_MESSAGE)


def _rate(passed, n):
    return passed / n if n else 0.0


def aggregate(recs):
    n = len(recs)
    passed = sum(1 for r in recs if r["passed"])
    per_check, per_case = {}, {}
    judge_scores, latencies = [], []
    tok = {"input": 0, "output": 0, "judge_input": 0, "judge_output": 0}
    costs, errors, truncated, fallbacks = [], 0, 0, 0
    for r in recs:
        c = per_case.setdefault(r["case_id"], {"n": 0, "passed": 0})
        c["n"] += 1
        c["passed"] += 1 if r["passed"] else 0
        if r.get("error"):
            errors += 1
        truncated += 1 if r.get("truncated") else 0
        fallbacks += 1 if r.get("fallback_used") else 0
        cand = r.get("candidate")
        if cand:
            tok["input"] += cand["input_tokens"] + cand.get("cache_creation_tokens", 0) + cand.get("cache_read_tokens", 0)
            tok["output"] += cand["output_tokens"]
            if not r.get("error"):
                latencies.append(cand["latency_ms"])
        costs.append(r.get("cost"))
        for ch in r["checks"]:
            pc = per_check.setdefault(ch["label"], {"n": 0, "passed": 0})
            pc["n"] += 1
            pc["passed"] += 1 if ch["passed"] else 0
            j = ch.get("judge")
            if j:
                tok["judge_input"] += j["input_tokens"]
                tok["judge_output"] += j["output_tokens"]
                if j.get("score") is not None:
                    judge_scores.append(j["score"])
    for d in list(per_check.values()) + list(per_case.values()):
        d["rate"] = _rate(d["passed"], d["n"])
    total_cost = _sum_costs(costs) if recs else 0.0
    return {
        "n": n, "passed": passed, "pass_rate": _rate(passed, n), "ci95": wilson_interval(passed, n),
        "errors": errors, "truncated": truncated, "fallbacks": fallbacks, "per_check": per_check, "per_case": per_case,
        "judge_mean": (sum(judge_scores) / len(judge_scores)) if judge_scores else None,
        "judge_n": len(judge_scores),
        "latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
                       "mean": (sum(latencies) / len(latencies)) if latencies else None},
        "tokens": tok,
        "cost_total": total_cost,
        "cost_per_sample": (total_cost / n) if (total_cost is not None and n) else None,
    }


NOISE_NOTE = ("With small sample counts, differences may be noise. Pass rates come with 95% Wilson "
              "intervals. A version only wins when it has at least 10 samples per version AND the 95% "
              "intervals do not overlap; fewer than 10 samples per version, or overlapping intervals, "
              "give 'inconclusive'.")


def compare(aggregates, a, b):
    A, B = aggregates[a], aggregates[b]
    delta = B["pass_rate"] - A["pass_rate"]
    n_min = min(A["n"], B["n"])
    diff_samples = abs(B["passed"] - A["passed"])
    leader = b if delta > 0 else (a if delta < 0 else None)
    if diff_samples < 1:
        verdict, reason = "tie", "identical pass counts"
    elif n_min < 10:
        verdict, reason = "inconclusive", "fewer than 10 samples per version"
    else:
        ca, cb = A["ci95"], B["ci95"]
        if ca and cb and not (ca[1] < cb[0] or cb[1] < ca[0]):
            verdict, reason = "inconclusive", "95% intervals overlap"
        else:
            verdict, reason = leader, "95% intervals do not overlap"
    checks_delta = {}
    for label in sorted(set(A["per_check"]) | set(B["per_check"])):
        ra = A["per_check"].get(label, {}).get("rate")
        rb = B["per_check"].get(label, {}).get("rate")
        checks_delta[label] = {a: ra, b: rb, "delta": (rb - ra) if (ra is not None and rb is not None) else None}
    return {
        "a": a, "b": b, "delta_pass_rate": delta, "verdict": verdict, "leader": leader,
        "reason": reason, "per_check_delta": checks_delta, "note": NOISE_NOTE,
    }
