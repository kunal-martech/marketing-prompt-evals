"""Markdown, JSON and HTML reports."""
import html
import json
import os
import re
from datetime import datetime, timezone

MOCK_BANNER = ("MOCK RUN \u2014 outputs from a deterministic fake model, not Claude; "
               "costs/latency simulated")


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "suite"


def pct(x):
    return "n/a" if x is None else "%.0f%%" % (x * 100)


def rate_ci(agg_like):
    ci = agg_like.get("ci95")
    base = pct(agg_like["pass_rate"])
    if ci:
        return "%s (%s\u2013%s)" % (base, pct(ci[0]), pct(ci[1]))
    return base


def money(c):
    return "unknown price" if c is None else "$%.4f" % c


def ms(x):
    return "n/a" if x is None else "%.0f" % x


def _verdict_text(cmp_):
    return ("(mock) " if cmp_.get("mock") else "") + _verdict_core(cmp_)


def _verdict_core(cmp_):
    v = cmp_["verdict"]
    n_cases = cmp_.get("n_cases")
    cases = "; %d cases" % n_cases if n_cases is not None else ""
    pr = cmp_.get("paired")
    paired = ("; per case: %s better in %d, %s better in %d, same in %d" % (
        cmp_["a"], pr["a_better"], cmp_["b"], pr["b_better"], pr["same"])) if pr else ""
    lead = " (leading: %s)" % cmp_["leader"] if cmp_["leader"] and v == "inconclusive" else ""
    if v == "inconclusive" and cmp_["reason"] == "too few cases":
        return "inconclusive (too few cases)%s \u2014 %d cases, need at least %d%s" % (
            lead, n_cases or 0, cmp_.get("min_cases", 5), paired)
    if v in ("tie", "inconclusive"):
        return "%s%s \u2014 %s%s%s" % (v, lead, cmp_["reason"], cases, paired)
    return "winner: %s \u2014 %s%s%s" % (v, cmp_["reason"], cases, paired)


def partial_banner(m):
    return "PARTIAL REPORT \u2014 run stopped early: %s. Only the samples completed so far are included." % (
        m.get("abort_reason") or "unknown reason")


def _fence(text):
    longest = max([len(m) for m in re.findall(r"`+", text)] + [2])
    f = "`" * (longest + 1)
    return "%s\n%s\n%s" % (f, text, f)


def md_text(text):
    """Make model-controlled text safe for inline Markdown: one line, no HTML, no table breaks."""
    t = str(text).replace("\r\n", "\n").replace("\n", " \u21b5 ")
    t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # backslash first, then every character that can start Markdown formatting, a link or an image
    return re.sub(r"([\\|\[\]()*_!`])", r"\\\1", t)


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def _summary_rows(results):
    rows = []
    for p in results["meta"]["prompts"]:
        a = results["aggregates"][p]
        rows.append([
            p, str(a["n"]), "%d/%d" % (a["passed"], a["n"]), rate_ci(a),
            "n/a" if a["judge_mean"] is None else "%.2f" % a["judge_mean"],
            ms(a["latency_ms"]["p50"]), ms(a["latency_ms"]["p95"]), ms(a["latency_ms"]["mean"]),
            "%d / %d" % (a["tokens"]["input"], a["tokens"]["output"]),
            "%d / %d" % (a["tokens"]["judge_input"], a["tokens"]["judge_output"]),
            money(a["cost_total"]), money(a["cost_per_sample"]), str(a["errors"]),
            str(a["judge_errors"]), str(a["refused"]), str(a["truncated"]), str(a["fallbacks"]),
        ])
    head = ["Prompt", "Samples", "Passed", "Pass rate (95% CI)", "Judge mean", "p50 ms", "p95 ms",
            "mean ms", "Tokens in/out", "Judge tokens in/out", "Cost total", "Cost/sample", "Errors",
            "Judge errors", "Refused", "Truncated", "Fallback"]
    return head, rows


def _check_rows(results):
    """One row per check key (index based); the truncated label is for display only."""
    prompts = results["meta"]["prompts"]
    keys, label_of = [], {}
    for p in prompts:
        for key, d in results["aggregates"][p]["per_check"].items():
            if key not in keys:
                keys.append(key)
                label_of[key] = d.get("label", key)
    shown = {}
    for key in keys:
        shown.setdefault(label_of[key], []).append(key)
    rows = []
    for key in keys:
        label = label_of[key]
        if len(shown[label]) > 1:
            label = "%s [%s]" % (label, key)
        row = [label]
        vals = []
        for p in prompts:
            d = results["aggregates"][p]["per_check"].get(key)
            row.append("n/a" if not d else "%s (%d/%d)" % (pct(d["rate"]), d["passed"], d["n"]))
            vals.append(d["rate"] if d else None)
        if len(prompts) == 2:
            row.append("n/a" if None in vals else "%+.0f pts" % ((vals[1] - vals[0]) * 100))
        rows.append(row)
    head = ["Check"] + prompts + (["Delta (B - A)"] if len(prompts) == 2 else [])
    return head, rows


def _case_rows(results):
    prompts = results["meta"]["prompts"]
    rows = []
    for cid in results["meta"]["cases"]:
        row = [cid]
        for p in prompts:
            d = results["aggregates"][p]["per_case"].get(cid)
            row.append("n/a" if not d else "%s (%d/%d)" % (pct(d["rate"]), d["passed"], d["n"]))
        rows.append(row)
    return ["Case"] + prompts, rows


def _header_lines(results):
    m = results["meta"]
    lines = [
        ("Mode", "MOCK" if m["mock"] else "REAL (Claude API)"),
        ("Model", m["model"]),
        ("Judge model", m["judge_model"]),
        ("Effort", m["effort"]),
        ("Samples per case", str(m["samples"])),
        ("Judge effort / max tokens", "%s / %s" % (m["judge_effort"], m["judge_max_tokens"])),
        ("Generated (UTC)", results["generated_at"]),
        ("Cost basis", m["cost_label"]),
        ("Price source", m["price_source"]),
    ]
    if m.get("price_override"):
        lines.append(("Price override (per 1M tokens)",
                      "input=%s output=%s" % (m["price_override"]["input"], m["price_override"]["output"])))
    return lines


def _sample_check_text(ch):
    return "%s %s \u2014 %s" % ("PASS" if ch["passed"] else "FAIL", ch["label"], ch["detail"])


def to_markdown(results):
    m = results["meta"]
    out = ["# Prompt eval report: %s" % md_text(m["suite"]), ""]
    if m["mock"]:
        out += ["> **%s**" % MOCK_BANNER, ""]
    if m.get("partial"):
        out += ["> **%s**" % partial_banner(m), ""]
    if m["description"]:
        out += [md_text(m["description"]), ""]
    out += ["- **%s:** %s" % (k, md_text(v)) for k, v in _header_lines(results)]
    if m.get("judge_note"):
        out += ["", "> Note: " + m["judge_note"]]
    out += ["", "All costs are estimates.", "", "## Summary", ""]
    head, rows = _summary_rows(results)
    out += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    cmp_ = results["comparison"]
    if cmp_:
        out += ["", "**Comparison %s vs %s:** pass-rate delta %+.0f pts; %s." % (
            cmp_["a"], cmp_["b"], cmp_["delta_pass_rate"] * 100, _verdict_text(cmp_)),
            "", "_%s_" % cmp_["note"]]
    if m.get("comparison_note"):
        out += ["", "_%s_" % m["comparison_note"]]
    out += ["", "## Per-check pass rates", ""]
    head, rows = _check_rows(results)
    out += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    out += ["", "## Per-case pass rates", ""]
    head, rows = _case_rows(results)
    out += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    out += ["", "## Judge prompt template (verbatim)", "", _fence(results["judge_template"]), "",
            "## Sample details", ""]
    for s in results["samples"]:
        out.append("### %s / %s / sample %d \u2014 %s" % (
            md_text(s["prompt"]), md_text(s["case_id"]), s["sample"] + 1, "PASS" if s["passed"] else "FAIL"))
        if s.get("error"):
            out += ["", "ERROR: " + md_text(s["error"]), ""]
            continue
        out += ["", "Output: " + md_text(s["output"]), ""]
        if s.get("fallback_used"):
            out += ["Marker: FALLBACK (served by %s)" % md_text(s.get("served_model", "")), ""]
        if s.get("note"):
            out += ["Note: %s" % md_text(s["note"]), ""]
        for ch in s["checks"]:
            out.append("- " + md_text(_sample_check_text(ch)))
        out.append("")
    return "\n".join(out) + "\n"


def _h(x):
    return html.escape(str(x), quote=True)


def _table(head, rows):
    t = ["<table><thead><tr>%s</tr></thead><tbody>" % "".join("<th>%s</th>" % _h(c) for c in head)]
    for r in rows:
        t.append("<tr>%s</tr>" % "".join("<td>%s</td>" % _h(c) for c in r))
    t.append("</tbody></table>")
    return "\n".join(t)


_CSS = """
body{font-family:system-ui,sans-serif;max-width:1100px;margin:2em auto;padding:0 1em;color:#1a1a1a;line-height:1.45}
table{border-collapse:collapse;margin:1em 0;font-size:.9em}th,td{border:1px solid #ccc;padding:4px 8px;text-align:left}
th{background:#f0f0f0}.banner{background:#fff3cd;border:2px solid #b58900;padding:.6em 1em;font-weight:bold}
.pass{color:#0a6b2a;font-weight:bold}.fail{color:#b00020;font-weight:bold}
pre{background:#f7f7f7;border:1px solid #ddd;padding:.6em;white-space:pre-wrap;word-break:break-word}
.sample{border-top:1px solid #ddd;margin-top:1em;padding-top:.5em}.note{color:#555;font-style:italic}
"""


def to_html(results):
    m = results["meta"]
    p = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
         "<title>Prompt eval report: %s</title>" % _h(m["suite"]), "<style>%s</style></head><body>" % _CSS,
         "<h1>Prompt eval report: %s</h1>" % _h(m["suite"])]
    if m["mock"]:
        p.append('<div class="banner">%s</div>' % _h(MOCK_BANNER))
    if m.get("partial"):
        p.append('<div class="banner">%s</div>' % _h(partial_banner(m)))
    if m["description"]:
        p.append("<p>%s</p>" % _h(m["description"]))
    p.append("<ul>%s</ul>" % "".join("<li><b>%s:</b> %s</li>" % (_h(k), _h(v)) for k, v in _header_lines(results)))
    if m.get("judge_note"):
        p.append("<p><b>Note:</b> %s</p>" % _h(m["judge_note"]))
    p.append("<p>All costs are estimates.</p><h2>Summary</h2>")
    p.append(_table(*_summary_rows(results)))
    cmp_ = results["comparison"]
    if cmp_:
        p.append("<p><b>Comparison %s vs %s:</b> pass-rate delta %+.0f pts; %s.</p><p class=\"note\">%s</p>" % (
            _h(cmp_["a"]), _h(cmp_["b"]), cmp_["delta_pass_rate"] * 100, _h(_verdict_text(cmp_)), _h(cmp_["note"])))
    if m.get("comparison_note"):
        p.append('<p class="note">%s</p>' % _h(m["comparison_note"]))
    p.append("<h2>Per-check pass rates</h2>" + _table(*_check_rows(results)))
    p.append("<h2>Per-case pass rates</h2>" + _table(*_case_rows(results)))
    p.append("<h2>Judge prompt template (verbatim)</h2><pre>%s</pre>" % _h(results["judge_template"]))
    p.append("<h2>Sample details</h2>")
    for s in results["samples"]:
        label = '<span class="%s">%s</span>' % ("pass" if s["passed"] else "fail", "PASS" if s["passed"] else "FAIL")
        p.append('<div class="sample"><h3>%s / %s / sample %d \u2014 %s</h3>' % (
            _h(s["prompt"]), _h(s["case_id"]), s["sample"] + 1, label))
        if s.get("error"):
            p.append('<p><span class="fail">ERROR</span>: %s</p></div>' % _h(s["error"]))
            continue
        p.append("<pre>%s</pre>" % _h(s["output"]))
        if s.get("fallback_used"):
            p.append("<p><b>FALLBACK</b> (served by %s)</p>" % _h(s.get("served_model", "")))
        if s.get("note"):
            p.append('<p class="note">Note: %s</p>' % _h(s["note"]))
        p.append("<ul>")
        for ch in s["checks"]:
            cls = "pass" if ch["passed"] else "fail"
            p.append('<li><span class="%s">%s</span> %s \u2014 %s</li>' % (
                cls, "PASS" if ch["passed"] else "FAIL", _h(ch["label"]), _h(ch["detail"])))
        p.append("</ul></div>")
    p.append("</body></html>")
    return "\n".join(p) + "\n"


def to_json(results):
    return json.dumps(results, indent=2, ensure_ascii=False) + "\n"


def open_exclusive(out_dir, slug, stamp, ext, base=None):
    """Create <slug>-<stamp>[-N].<ext> with mode "x" (never overwrites). Returns (file, path, base)."""
    os.makedirs(out_dir, exist_ok=True)
    n = 1
    while True:
        b = base if (base and n == 1) else "%s-%s%s" % (slug, stamp, "" if n == 1 else "-%d" % n)
        path = os.path.join(out_dir, "%s.%s" % (b, ext))
        try:
            return open(path, "x", encoding="utf-8"), path, b
        except FileExistsError:
            n += 1
            base = None


def make_stamp():
    return datetime.now(timezone.utc)


def write_reports(results, out_dir, formats=("md", "json", "html"), base=None):
    """Write reports; returns {format: path}. Names: <suite-slug>-<UTC timestamp>[-N].<ext>.

    Files are opened exclusively: an existing file is never overwritten, the next suffix is tried.
    """
    now = make_stamp()
    results["generated_at"] = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    slug = slugify(results["meta"]["suite"])
    os.makedirs(out_dir, exist_ok=True)
    renderers = {"md": to_markdown, "json": to_json, "html": to_html}
    n = 1
    while True:
        b = base if (base and n == 1) else "%s-%s%s" % (slug, stamp, "" if n == 1 else "-%d" % n)
        opened = []
        try:
            for fmt in formats:
                path = os.path.join(out_dir, "%s.%s" % (b, fmt))
                opened.append((fmt, path, open(path, "x", encoding="utf-8")))
        except FileExistsError:
            for _fmt, path, fh in opened:   # undo this attempt, then try the next suffix
                fh.close()
                os.remove(path)
            n += 1
            continue
        paths = {}
        for fmt, path, fh in opened:
            with fh:
                fh.write(renderers[fmt](results))
            paths[fmt] = path
        return paths
