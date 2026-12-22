"""Load and validate evaluation suites (JSON; YAML only if PyYAML is installed)."""
import json
import os

from . import checks
from .templating import placeholders

EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_MODEL = "claude-opus-5-5"


class SuiteError(Exception):
    pass


class Suite:
    def __init__(self, data, path=None):
        self.path = path
        self.name = data["name"]
        self.description = data.get("description", "")
        self.model = data.get("model", DEFAULT_MODEL)
        self.judge_model = data.get("judge_model")
        self.effort = data.get("effort", "low")
        self.max_tokens = data.get("max_tokens", 4000)
        self.judge_max_tokens = data.get("judge_max_tokens", 4000)
        self.judge_effort = data.get("judge_effort", "low")
        self.samples = data.get("samples", 3)
        self.system = data.get("system", "")
        self.prompts = data["prompts"]
        self.cases = data["cases"]
        self.checks = data.get("checks", [])

    def case_checks(self, case):
        return list(self.checks) + list(case.get("checks", []))


def _read(path):
    if not os.path.isfile(path):
        raise SuiteError("suite file not found: %s" % path)
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    if path.lower().endswith((".yaml", ".yml")):
        try:
            import yaml  # optional
        except ImportError:
            raise SuiteError("YAML suites need PyYAML: use a JSON suite or `pip install pyyaml`")
        try:
            return yaml.safe_load(raw)
        except Exception as e:
            raise SuiteError("invalid YAML in %s: %s" % (path, e))
    try:
        return json.loads(raw)
    except ValueError as e:
        raise SuiteError("invalid JSON in %s: %s" % (path, e))


def validate_data(data):
    """Return a list of problems (empty = valid)."""
    errs = []
    if not isinstance(data, dict):
        return ["suite must be a JSON object"]
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        errs.append("'name' must be a non-empty string")
    for key in ("model", "judge_model", "system", "description"):
        if key in data and not isinstance(data[key], str):
            errs.append("'%s' must be a string" % key)
    if "effort" in data and data["effort"] not in EFFORTS:
        errs.append("'effort' must be one of %s" % ", ".join(EFFORTS))
    if "judge_effort" in data and data["judge_effort"] not in EFFORTS:
        errs.append("'judge_effort' must be one of %s" % ", ".join(EFFORTS))
    for key in ("max_tokens", "samples", "judge_max_tokens"):
        if key in data and (isinstance(data[key], bool) or not isinstance(data[key], int) or data[key] < 1):
            errs.append("'%s' must be a positive integer" % key)
    prompts = data.get("prompts")
    if not isinstance(prompts, dict) or not prompts:
        errs.append("'prompts' must be an object with at least one prompt (e.g. \"A\": \"...\")")
        prompts = {}
    for name, text in prompts.items():
        if not isinstance(text, str) or not text.strip():
            errs.append("prompt '%s' must be a non-empty string" % name)
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        errs.append("'cases' must be a non-empty list")
        cases = []
    suite_checks = data.get("checks", [])
    if not isinstance(suite_checks, list):
        errs.append("'checks' must be a list")
        suite_checks = []
    for i, spec in enumerate(suite_checks):
        for p in checks.validate_spec(spec):
            errs.append("checks[%d]: %s" % (i, p))
    seen_ids = set()
    any_checks = bool(suite_checks)
    for i, case in enumerate(cases):
        where = "cases[%d]" % i
        if not isinstance(case, dict):
            errs.append("%s must be an object" % where)
            continue
        cid = case.get("id")
        if not isinstance(cid, str) or not cid:
            errs.append("%s needs a string 'id'" % where)
        elif cid in seen_ids:
            errs.append("%s: duplicate case id '%s'" % (where, cid))
        else:
            seen_ids.add(cid)
        cvars = case.get("vars")
        if not isinstance(cvars, dict):
            errs.append("%s needs a 'vars' object" % where)
            cvars = {}
        case_checks = case.get("checks", [])
        if not isinstance(case_checks, list):
            errs.append("%s: 'checks' must be a list" % where)
            case_checks = []
        any_checks = any_checks or bool(case_checks)
        for j, spec in enumerate(case_checks):
            for p in checks.validate_spec(spec):
                errs.append("%s.checks[%d]: %s" % (where, j, p))
        label = "case '%s'" % (cid if isinstance(cid, str) else i)
        texts = [("prompt '%s'" % n, t) for n, t in prompts.items() if isinstance(t, str)]
        if isinstance(data.get("system"), str):
            texts.append(("system", data["system"]))
        for spec in list(suite_checks) + list(case_checks):
            if isinstance(spec, dict) and spec.get("type") == "llm_judge" and isinstance(spec.get("rubric"), str):
                texts.append(("llm_judge rubric", spec["rubric"]))
            if isinstance(spec, dict) and spec.get("type") in ("must_contain", "must_not_contain", "banned_words"):
                for v in (spec["value"] if isinstance(spec.get("value"), list) else [spec.get("value")]):
                    if isinstance(v, str):
                        texts.append(("check '%s' value" % spec["type"], v))
        for where_t, t in texts:
            missing = [n for n in placeholders(t) if n not in cvars]
            if missing:
                errs.append("%s: %s uses undefined variable(s): %s" % (label, where_t, ", ".join(missing)))
    if not any_checks:
        errs.append("no checks defined: add suite-level 'checks' or per-case 'checks'")
    return errs


def load_suite(path):
    data = _read(path)
    errs = validate_data(data)
    if errs:
        raise SuiteError("invalid suite %s:\n  - %s" % (path, "\n  - ".join(errs)))
    return Suite(data, path)
