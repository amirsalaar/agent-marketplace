# Eval Operations

Evals pay off when they run without anyone remembering to run them. The end
state is a loop: CI blocks regressions on known failures, production
monitoring finds new ones, error analysis turns them into evaluators, and the
new evaluators join CI.

Sources: Husain and Shankar's Phase 3 on Lenny's Newsletter is paywalled. This
reference rebuilds it from their free material: the evals FAQ
(https://hamel.dev/blog/posts/evals-faq/), the "How to deploy evals"
flashcard, the Nova Escola case study
(https://hamel.dev/notes/llm/ai-product-engineering/evals-production.html),
and https://hamel.dev/blog/posts/evals/. Also Khan's production-monitoring
phase and later walkthrough
(https://amankhan1.substack.com/p/beginners-guide-to-ai-evals-walkthrough).
The authors publish no alert thresholds or statistical tests for comparing CI
runs; where this file gives one, it is standard statistics, not theirs.

## Contents

- [Three surfaces](#three-surfaces)
- [CI regression suite](#ci-regression-suite)
- [Release gate](#release-gate)
- [Production monitoring](#production-monitoring)
- [Guardrails are not evaluators](#guardrails-are-not-evaluators)
- [Cadence](#cadence)
- [Keep judges honest](#keep-judges-honest)
- [Retire and refresh evals](#retire-and-refresh-evals)
- [Rollout of a change](#rollout-of-a-change)

## Three surfaces

| | CI | Online monitoring | Guardrails |
|---|---|---|---|
| Goal | Prevent regressions | Find new failures, track quality | Block high-impact errors |
| When | Before merge | After the response, async | Before the response, inline |
| Checks | Code evaluators, validated judges | Code evaluators, validated judges, A/B | Code checks, small fast classifiers |
| Data | Curated dataset | Sampled production traffic | 100% of traffic |
| On failure | Block the merge | Alert and route traces to review | Block, retry, or fall back |

## CI regression suite

- Build a small, purpose-built dataset, often 100 or more examples: core
  features, one case per past bug, and known edge cases. Seed it from the
  failure modes found in error analysis. Every important workflow and known
  failure should appear, and it should still be cheap enough to run on every
  change.
- Every fixed failure gets a regression case, checked by code where possible
  and by a validated judge where not.
- CI runs often, so favor code evaluators. Run expensive judges on a subset or
  on a schedule if cost bites.
- Rerun the same dataset through every prompt, model, retrieval, or tool
  change and compare against the last accepted baseline. Khan calls evals "the
  final boss" of A/B testing prompts.
- Version prompts, models, datasets, and evaluators together, and store
  results over time with those versions attached. Scores from different
  dataset versions are not comparable; that is expected.
- A 100% pass rate usually means the suite is too easy, not that the product
  is perfect. Keep adding the hard cases production surfaces.

Model outputs vary between runs. For small suites, repeat borderline cases or
the whole run a few times before calling a one-case difference a regression
(standard practice, not from the authors).

## Release gate

Every evaluator returns pass or fail. Report a **pass-all rate**: an example
passes only if it passes every check (80 of 100 passing everything is 80%),
with drill-down to each check's pass rate.

Group checks by severity. One pass-all rate covers checks that must block a
release, such as policy violations, data leaks, and broken tool calls. Another
covers issues you tolerate and track. Agree with the user which checks block.

Avoid weighted composite scores. A dashboard moving from 3.2 to 3.7 says
nothing about which failure got better and is usually performative.

## Production monitoring

- Production traffic has no reference answers, so rely on reference-free
  evaluators: code checks and validated judges.
- Run cheap checks on every trace and expensive judges on a sample, for
  example nightly. Nova Escola runs its suite daily on 2% of production
  traffic.
- Report corrected pass rates with intervals (see
  [Evaluator suite](evaluator-suite.md#report-a-corrected-pass-rate)).
  Investigate when the interval's lower bound crosses the threshold agreed
  with the user, rather than on every wiggle of the point estimate.
- Route flagged traces into the review queue. Show pipeline version and
  evaluator results inline, with one action to add a trace to the CI dataset
  or file a bug.
- Put eval results next to a business outcome: Khan's example dashboard row
  reads eval score, human feedback, business metric, action. If eval scores
  rise while escalations or churn also rise, the eval measures the wrong
  thing.
- Thumbs-down can mean the bot correctly enforced a policy the user disliked.
  Treat feedback as a sampling signal, not ground truth.

## Guardrails are not evaluators

Guardrails run inline on every request and must be fast (milliseconds),
deterministic, and explainable: regex, blocklists, schema validators, small
classifiers. Use them for clear-cut, high-impact failures such as PII,
profanity, prompt injection, or malformed JSON. Their false positives are
production bugs, so version the rules, log every trigger, and watch trigger
rates.

Evaluators run after the response and measure nuanced quality. Promote one to
a guardrail only when its latency, cost, and error trade-off fit the request
path. A slow, non-deterministic LLM judge almost never belongs inline.

## Cadence

| When | What |
|---|---|
| Every change | Code evaluators and the CI dataset |
| Daily or nightly | Judges on a production sample |
| Weekly | Review 10 to 20 traces, focused on outliers and monitoring flags, plus a few random |
| Every 2 to 4 weeks | A full error-analysis cycle on 100+ fresh traces |
| After new features, prompt or model changes, incidents, complaint spikes, or metric drift | An error-analysis cycle, regardless of schedule |

New systems review weekly until failure patterns stabilize; mature ones can
drop to monthly. After setup, the authors estimate about 30 minutes a week of
review keeps the loop alive.

## Keep judges honest

Judge agreement with humans decays as the product and its traffic change. In
Khan's walkthrough, agreement went from 80% to 65% in four weeks without
updates.

- Keep humans labeling a slice of judge verdicts. Khan pulls 100 random
  verdicts every Friday for human labels and keeps about 10% under continuous
  review.
- Re-validate TPR and TNR on a fresh test set after changing the judge prompt
  or model, after a product change that shifts outputs, or when production
  intervals widen unexpectedly.
- Pin dated judge model versions. A provider alias upgrade silently changes
  every number.
- Expect criteria drift: when outputs change, the expert's standard may
  change too. Update definitions and labels, then re-validate.

## Retire and refresh evals

Decide how often each evaluator runs from its cost, whether it still fails
sometimes, and the business cost of the failure it guards.

- An expensive judge that always passes and guards a medium-cost failure:
  retire it or run it every couple of weeks.
- A cheap code check that always passes: keep it on every change.
- A judge on a new policy that often fails: run it as often as possible.
- A judge on a high-cost failure (legal, safety, data disclosure) that always
  passes: run it before every release, and make its cases harder.
- A judge on a minor formatting preference: replace it with code or drop it.

Phase out expensive judges more aggressively than cheap checks. For long-run
trends, track product metrics such as retention and escalation rate; eval
suites change too often to serve as the long-run line.

## Rollout of a change

Khan's controlled launch: internal dogfooding, then about 1% of traffic while
watching eval results, latency, escalation rate, and satisfaction. Stay there
until the major issues found are fixed (two weeks in his example), then widen
to 5% and beyond. Advance on what you learn, not on the calendar.
