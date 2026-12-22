# Product notes: marketing-prompt-evals

Status: v1 shipped as a CLI. Author: Kunal Yadav. All metrics below are proposed; none have been measured.

## Problem

Marketing teams use AI tools to write ad copy, meta descriptions and email subject lines. Prompts are edited ad hoc and judged by reading one or two outputs. Failures that matter (a headline over the platform's character limit, a banned claim such as "guaranteed", the wrong tone) are found after publishing, or by a reviewer doing manual work. When a prompt is changed there is no way to tell whether it got better or worse across the cases that matter.

## Target users

- **Marketing ops and content leads**: own prompt libraries and brand rules, need a repeatable check before a prompt is shared with the team.
- **Growth marketers**: iterate on ad and email copy quickly, want to compare two prompt versions with evidence.
- **PMs owning AI features**: need a lightweight eval habit for prompts that ship inside a product.

## Jobs to be done

- When I change a prompt, I want to see whether it still meets our rules on every case, so I do not ship a regression.
- When I have two prompt versions, I want an honest comparison that says "not enough data" when that is the truth.
- When someone asks if a prompt is safe to use, I want a report I can show them.
- When I run this on a real model, I want to know the cost before I spend it.

## What is in v1

- CLI: `run`, `validate`, `list-checks`.
- Suite files in JSON: prompt versions, cases, checks.
- 11 check types: length (chars, words), must/must-not contain, banned words, regex, reading level, JSON schema, LLM judge.
- A/B comparison with Wilson 95% intervals and a verdict (tie, inconclusive, winner).
- Reports in Markdown, JSON and HTML, including the judge prompt, latency and estimated cost.
- Mock mode: a deterministic fake model, so anyone can try the tool with no key and no install.
- Real mode: Claude via the optional `anthropic` SDK, with a call count and cost ceiling shown before running.
- Three example suites and a sample report.

## What was cut, and why

| Cut | Why |
|---|---|
| Web UI | A CLI plus an HTML report covers v1 learning goals at a fraction of the build cost. Revisit if non-technical users cannot get through setup. |
| Prompt auto-optimization | Needs a trustworthy eval first. Optimizing against weak checks teaches the optimizer to game them. |
| Multi-provider support | One provider keeps the real-mode path small and testable. The model client is a separate file, so adding others later is contained. |
| Database or run history | Reports are files you can keep in a folder or in version control. History adds storage and privacy questions with no proven demand. |
| Statistics beyond the Wilson interval | The audience needs a clear "is this difference real?" signal, not a statistics toolkit. A conservative rule (10+ samples, non-overlapping intervals) is easier to explain. |
| YAML as a default format | JSON needs no dependency. YAML works only through optional PyYAML. |

## Success metrics (proposed, not measured)

Leading:
- Number of suites created per team.
- Runs per week.
- Share of prompts that have a suite before going live.

Quality:
- Pass rate on held-out cases (cases not used while tuning the prompt).
- Judge-human agreement rate: how often an LLM judge's pass/fail matches a human reviewer on a sampled set.

Guardrail:
- Cost per run, so evals stay cheap enough to run on every prompt change.

## Risks

- **Weak checks give false confidence.** A prompt can pass every rule and still be poor copy. Mitigation: judge checks, human spot-checks, documented limitations.
- **LLM judges can be wrong or biased.** Mitigation: the judge prompt and reason are shown in every report; track judge-human agreement.
- **Small samples mislead.** Mitigation: intervals shown, "inconclusive" is the default outcome.
- **Mock results get mistaken for real ones.** Mitigation: every mock report carries a banner and the README says so plainly.
- **Cost surprises in real mode.** Mitigation: call count and ceiling shown first, confirmation required.
- **Price table goes stale.** Costs are labelled estimates with a dated source.
- **Real mode has had limited testing** beyond a fake client.

## Next steps

1. Run real-mode suites on two or three real prompt libraries and record what breaks.
2. Collect human labels on a sample of outputs and measure judge-human agreement.
3. Add suites for brand-voice rewrites and product descriptions.
4. Add a CI example that uses `--fail-under`.
5. Decide, from user feedback, whether a web UI or run history is worth building.
