import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace as NS

from tests import helpers
from promptevals import cli, report, suite as suite_mod
from promptevals.models import ClaudeModel, FALLBACK_BETA, MockModel
from promptevals.runner import run_suite


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def make_results(output_override=None):
    s = suite_mod.Suite(helpers.tiny_suite_data(checks=[
        {"type": "max_chars", "value": 20}, {"type": "llm_judge", "rubric": "nice?"}]))
    m = MockModel()
    res = run_suite(s, m, m, prompt_names=["A", "B"], samples=2, effort="low", max_tokens=100,
                    model_name="claude-opus-5-5", judge_model_name="claude-opus-5-5", mock=True)
    if output_override:
        res["samples"][0]["output"] = output_override
    return res


class TestReports(unittest.TestCase):
    def test_files_written_and_mock_banner(self):
        with tempfile.TemporaryDirectory() as d:
            paths = report.write_reports(make_results(), d)
            self.assertEqual(set(paths), {"md", "json", "html"})
            for p in paths.values():
                self.assertTrue(os.path.getsize(p) > 100)
                self.assertRegex(os.path.basename(p), r"^tiny-\d{8}T\d{6}Z\.")
            with open(paths["md"]) as fh:
                md = fh.read()
            self.assertIn("MOCK RUN", md)
            self.assertIn("Judge prompt template", md)
            self.assertIn("Anthropic claude-api skill price table, cached 2026-11-03", md)
            with open(paths["json"]) as fh:
                data = json.load(fh)
            self.assertIn("samples", data)
            self.assertTrue(data["meta"]["mock"])

    def test_html_escapes_model_output(self):
        res = make_results("<script>alert(1)</script>")
        res["generated_at"] = "x"
        page = report.to_html(res)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("http://", page.replace("<!DOCTYPE", ""))  # no external assets
        self.assertIn("PASS", page)

    def test_markdown_fence_survives_backticks(self):
        self.assertTrue(report._fence("a ``` b").startswith("````"))

    def test_no_api_key_in_reports(self):
        fake = "sk-ant-api03-FAKEKEYFORTESTING1234567890"
        old = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = fake
        try:
            with tempfile.TemporaryDirectory() as d:
                code, out, err = run_cli(["run", os.path.join(helpers.SUITES_DIR, "google_ads_headlines.json"),
                                          "--mock", "--out", d])
                self.assertEqual(code, 0)
                blob = out + err
                for f in os.listdir(d):
                    with open(os.path.join(d, f)) as fh:
                        blob += fh.read()
                self.assertNotIn(fake, blob)
                self.assertNotIn("sk-ant", blob)
        finally:
            if old is None:
                del os.environ["ANTHROPIC_API_KEY"]
            else:
                os.environ["ANTHROPIC_API_KEY"] = old


class TestCLI(unittest.TestCase):
    def test_run_mock_each_example_suite(self):
        for f in sorted(os.listdir(helpers.SUITES_DIR)):
            with tempfile.TemporaryDirectory() as d:
                code, out, err = run_cli(["run", os.path.join(helpers.SUITES_DIR, f), "--mock", "--out", d])
                self.assertEqual(code, 0, err)
                self.assertIn("MOCK RUN", out)
                self.assertEqual(len(os.listdir(d)), 4)  # md, json, html + incremental jsonl
                jpath = [os.path.join(d, x) for x in os.listdir(d) if x.endswith(".json")][0]
                with open(jpath) as fh:
                    data = json.load(fh)
                a, b = data["aggregates"]["A"]["pass_rate"], data["aggregates"]["B"]["pass_rate"]
                self.assertGreater(b, a, f)
                self.assertLess(b, 1.0, f)

    def test_single_prompt_and_format(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = run_cli(["run", os.path.join(helpers.SUITES_DIR, "meta_descriptions.json"),
                                    "--mock", "--prompt", "B", "--format", "md", "--out", d])
            self.assertEqual(code, 0)
            self.assertEqual(sorted(os.path.splitext(f)[1] for f in os.listdir(d)), [".jsonl", ".md"])

    def test_fail_under_exit_code(self):
        path = os.path.join(helpers.SUITES_DIR, "google_ads_headlines.json")
        with tempfile.TemporaryDirectory() as d:
            # default gates on EVERY prompt: A scores 0%, so even a low bar fails
            self.assertEqual(run_cli(["run", path, "--mock", "--out", d, "--fail-under", "0.1"])[0], 1)
            self.assertEqual(run_cli(["run", path, "--mock", "--out", d, "--fail-under", "0.1",
                                      "--fail-under-prompt", "B"])[0], 0)
            self.assertEqual(run_cli(["run", path, "--mock", "--out", d, "--fail-under", "0.99"])[0], 1)
            self.assertEqual(run_cli(["run", path, "--mock", "--prompt", "A", "--out", d, "--fail-under", "0.5"])[0], 1)

    def test_validate_and_list_checks(self):
        path = os.path.join(helpers.SUITES_DIR, "email_subject_lines.json")
        self.assertEqual(run_cli(["validate", path])[0], 0)
        code, out, _ = run_cli(["list-checks"])
        self.assertEqual(code, 0)
        self.assertIn("llm_judge", out)

    def test_validate_bad_suite(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.json")
            with open(p, "w") as fh:
                json.dump({"name": "x", "prompts": {}, "cases": []}, fh)
            code, _, err = run_cli(["validate", p])
            self.assertEqual(code, 2)
            self.assertIn("prompts", err)

    def test_real_mode_sdk_missing_message(self):
        with mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: False)):
            code, _, err = run_cli(["run", os.path.join(helpers.SUITES_DIR, "google_ads_headlines.json")])
        self.assertEqual(code, 2)
        self.assertIn("pip install anthropic (or use --mock)", err)

    def test_real_mode_requires_yes_without_tty(self):
        with mock.patch.object(ClaudeModel, "sdk_available", staticmethod(lambda: True)), \
                mock.patch("sys.stdin", io.StringIO("")):
            code, out, err = run_cli(["run", os.path.join(helpers.SUITES_DIR, "google_ads_headlines.json")])
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)
        self.assertIn("API calls", out)
        self.assertIn("cost ceiling", out)


class FakeMessages:
    def __init__(self, resp, sink):
        self.resp, self.sink = resp, sink

    def create(self, **kwargs):
        self.sink.append(kwargs)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


def fake_client(resp):
    calls_beta, calls_plain = [], []
    client = NS(beta=NS(messages=FakeMessages(resp, calls_beta)), messages=FakeMessages(resp, calls_plain))
    return client, calls_beta, calls_plain


def fake_resp(text="Hello there", stop="end_turn", **extra):
    base = dict(
        content=[NS(type="thinking", thinking="hmm"), NS(type="text", text=text)],
        stop_reason=stop, model="claude-opus-5-5",
        usage=NS(input_tokens=10, output_tokens=5, cache_creation_input_tokens=None, cache_read_input_tokens=3),
        stop_details=None)
    base.update(extra)
    return NS(**base)


class TestClaudeModel(unittest.TestCase):
    def test_request_shape_with_fallback(self):
        client, beta, plain = fake_client(fake_resp())
        r = ClaudeModel("claude-opus-5-5", client=client).generate("sys", "hi", max_tokens=300, effort="low")
        self.assertEqual(len(beta), 1)
        self.assertEqual(plain, [])
        kw = beta[0]
        self.assertEqual(kw["output_config"], {"effort": "low"})
        self.assertEqual(kw["betas"], [FALLBACK_BETA])
        self.assertEqual(kw["extra_body"], {"fallbacks": "default"})
        self.assertEqual(kw["system"], "sys")
        self.assertEqual(kw["max_tokens"], 300)
        for banned in ("temperature", "top_p", "top_k", "thinking"):
            self.assertNotIn(banned, kw)
        self.assertEqual(kw["messages"], [{"role": "user", "content": "hi"}])
        self.assertEqual(r.text, "Hello there")  # thinking block skipped
        self.assertEqual((r.input_tokens, r.output_tokens), (10, 5))
        self.assertEqual((r.cache_creation_tokens, r.cache_read_tokens), (0, 3))
        self.assertFalse(r.mock)

    def test_no_fallback_uses_plain_endpoint_and_omits_empty_system(self):
        client, beta, plain = fake_client(fake_resp())
        ClaudeModel("m", fallback=False, client=client).generate("", "hi", effort="high")
        self.assertEqual(beta, [])
        self.assertNotIn("betas", plain[0])
        self.assertNotIn("extra_body", plain[0])
        self.assertNotIn("system", plain[0])
        self.assertEqual(plain[0]["output_config"], {"effort": "high"})

    def test_judge_request_has_json_schema_format(self):
        client, beta, _ = fake_client(fake_resp('{"score": 4, "reason": "ok"}'))
        from promptevals.judge import JUDGE_SCHEMA
        ClaudeModel(client=client).generate("", "p", effort="low", json_schema=JUDGE_SCHEMA)
        oc = beta[0]["output_config"]
        self.assertEqual(oc["effort"], "low")
        self.assertEqual(oc["format"]["type"], "json_schema")
        self.assertEqual(oc["format"]["schema"]["required"], ["score", "reason"])

    def test_refusal_handled(self):
        resp = fake_resp("should be dropped", stop="refusal", stop_details=NS(category="cyber"))
        client, _, _ = fake_client(resp)
        r = ClaudeModel(client=client).generate("", "p")
        self.assertTrue(r.refusal)
        self.assertEqual(r.text, "")
        self.assertIn("cyber", r.detail)
        r2 = ClaudeModel(client=fake_client(fake_resp(stop="refusal"))[0]).generate("", "p")
        self.assertTrue(r2.refusal)  # stop_details None is guarded

    def test_max_tokens_flagged_and_served_model_recorded(self):
        client, _, _ = fake_client(fake_resp(stop="max_tokens", model="claude-sonnet-5-5"))
        r = ClaudeModel(client=client).generate("", "p")
        self.assertTrue(r.truncated)
        self.assertEqual(r.model, "claude-sonnet-5-5")

    def test_errors_recorded_not_raised_and_key_redacted(self):
        class AuthenticationError(Exception):
            pass

        class APIStatusError(Exception):
            status_code = 500

        r = ClaudeModel(client=fake_client(AuthenticationError("bad key sk-ant-api03-SECRET1234567"))[0]).generate("", "p")
        self.assertIn("No valid credentials", r.error)
        self.assertNotIn("SECRET", r.error)
        r2 = ClaudeModel(client=fake_client(APIStatusError("oops sk-ant-api03-SECRET1234567"))[0]).generate("", "p")
        self.assertIn("HTTP 500", r2.error)
        self.assertNotIn("SECRET", r2.error)

    def test_runner_end_to_end_with_fake_client(self):
        client, _, _ = fake_client(fake_resp("Short tea line"))
        s = suite_mod.Suite(helpers.tiny_suite_data())
        res = run_suite(s, ClaudeModel(client=client), ClaudeModel(client=client), prompt_names=["B"],
                        samples=1, effort="low", max_tokens=100, model_name="claude-opus-5-5",
                        judge_model_name="claude-opus-5-5", mock=False)
        self.assertEqual(res["aggregates"]["B"]["passed"], 2)
        self.assertIsNotNone(res["aggregates"]["B"]["cost_total"])


class TestNoBannedWord(unittest.TestCase):
    def test_word_absent(self):
        pat = re.compile(r"\b" + "S" + "E" + "O" + r"\b", re.IGNORECASE)
        for sub in ("suites", "promptevals"):
            base = os.path.join(helpers.ROOT, sub)
            for root, _dirs, files in os.walk(base):
                for f in files:
                    if f.endswith((".py", ".json")):
                        with open(os.path.join(root, f), encoding="utf-8") as fh:
                            text = fh.read()
                        self.assertIsNone(pat.search(text), os.path.join(root, f))


if __name__ == "__main__":
    unittest.main()
