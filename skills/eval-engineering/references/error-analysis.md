# Error Analysis

Find how this product actually fails before choosing what to measure. Generic
metrics such as hallucination or toxicity scores rarely match the problems real
users hit, and a dashboard of them gets ignored. Error analysis produces the
list of failure modes that every later evaluator must trace back to.

Sources: Husain and Shankar, "Building eval systems that improve your AI
product" (Lenny's Newsletter, Sep 2025), Phase 1; their evals FAQ
(https://hamel.dev/blog/posts/evals-faq/); Parlance Labs, "Do Automated Evals
Work?" (https://parlance-labs.com/blog/posts/auto-evals/).

## Contents

- [Output](#output)
- [Appoint the principal domain expert](#appoint-the-principal-domain-expert)
- [Gather about 100 traces](#gather-about-100-traces)
- [Open coding](#open-coding)
- [Axial coding](#axial-coding)
- [Count and prioritize](#count-and-prioritize)
- [No traces yet](#no-traces-yet)
- [Off-the-shelf metrics](#off-the-shelf-metrics)
- [What the agent does and does not do](#what-the-agent-does-and-does-not-do)

## Output

- `evals/<suite>/error-analysis/annotations.csv`: one row per trace with
  `trace_id`, `human` (pass or fail), `critique`, and `failure_modes`.
- `evals/<suite>/error-analysis/failure-modes.md`: fewer than 10 named modes,
  each with a definition, an include and exclude boundary, two cited example
  traces, a count, and a severity note.
- A short ranked list for the human: which modes to fix directly, which need an
  evaluator, and which to ignore for now.

The annotations are not throwaway. Their pass/fail labels become judge ground
truth and their critiques become few-shot examples in
[Evaluator suite](evaluator-suite.md).

## Appoint the principal domain expert

Name one person as the final judge of quality: a psychologist for a mental
health bot, a lawyer for legal document analysis, often the PM. One judge gives
a consistent signal, avoids annotation conflicts, and prevents
too-many-cooks paralysis. Husain and Shankar call this role the benevolent
dictator.

Use several annotators only when the product spans domains or cultures one
person cannot judge. Then have them label an overlapping batch, measure
agreement (Cohen's kappa or raw percent agreement per failure mode), and
resolve disagreements into written definitions before labeling more.

Ask the user who this person is. If nobody has the authority to say "this
output is wrong", evals will stall later on arguments about labels.

## Gather about 100 traces

A trace is the complete record of one interaction: user input, assembled
context, model calls, tool calls and results, and the final output. For
multi-turn products, group traces by session.

1. Start with a random sample to build intuition about normal traffic.
2. Later, sample on purpose: traces with negative user feedback, outliers in
   conversation length, unusual numbers of tool calls or retries, high
   latency, errors, and new product surfaces. For large sets, cluster query
   embeddings and sample each cluster.
3. Keep some random traces in every batch. Targeted sampling alone only finds
   what you already suspected.

Export from whatever trace store the project uses (Langfuse, Arize Phoenix,
LangSmith, Braintrust, AgentCore Observability, plain logs). Render each trace
so a human can read it in under a minute: user turns, final answer, the
context the model saw, and a collapsed view of tool calls. Render domain
objects the way users see them (an email as an email). A reviewer who has to
scroll raw JSON will write thin critiques. The authors call a small custom
annotation view (one screen, hotkeys for pass and fail, a free-text box,
progress like "45 of 100") the single most impactful eval investment.

Review at least 100 traces, and keep going while new kinds of failure keep
appearing (theoretical saturation).

## Open coding

The expert reviews each trace, writes a free-form critique, and gives a binary
pass or fail. This works like structured journaling.

- **Pass:** explain why the output met the user's main need, and note anything
  worth improving.
- **Fail:** name the critical element that caused the failure, such as missing
  the user's goal, inventing a fact, or harming UX or security. When several
  things go wrong, name the first upstream error. Later errors are often
  consequences of it.

Describe what went wrong; do not root-cause yet. Record problems that are not
the model's fault too, such as a missing tracking link or a tool that returned
stale data. They are often the cheapest fixes.

Write critiques clearly enough that a new employee could follow them and that
they could serve as few-shot examples for a judge. Terse critiques ("bad
tone") are the most common failure of this step.

Example critique (apartment leasing assistant): "Fail. User asked whether a
virtual tour was available for unit 4B. The assistant offered to schedule one,
but the property does not offer virtual tours (not in the listing context).
Invented capability; user would show up to nothing."

Do not start from a list of categories. People cannot state their full
requirements up front, and the real success criteria appear while reviewing
outputs (Shankar et al., "Who Validates the Validators?", arXiv 2404.12272).
Premature categories hide the failures nobody predicted.

## Axial coding

Group the critiques into a taxonomy of concrete failure modes. Work in a
spreadsheet or annotation tool with tags.

Example modes from the leasing assistant:

| Failure mode | Definition |
|---|---|
| Conversation flow | Missing context from earlier turns, awkward or repeated replies |
| Handoff failure | Not recognizing when to transfer to a human |
| Rescheduling | Mishandling dates, times, or changes to an existing booking |

Once 30 to 50 traces are open-coded, an LLM can propose a first-pass grouping
from the critiques. A human must validate it, because models miss subtle
distinctions such as a flow issue versus a handoff failure.

- Aim for fewer than 10 primary modes. A usable set beats an exhaustive one.
- Name modes by observable behavior ("invents amenities"), not by vague
  quality words ("low quality").
- Give each mode an include and exclude boundary so two people would tag the
  same trace the same way.
- Re-tag all annotations after the taxonomy settles. Early tags drift.

## Count and prioritize

Tally the modes with a pivot table. Frequency alone does not set priority.
Weigh each mode by how often it occurs, how much it hurts the user or the
business, and how cheap the fix is.

Many failures need a fix, not an evaluator. A missing instruction, an
unstated preference (length, format), a wrong tool description, or a
formatting bug is often fixed in minutes. Fix it, spot-check a few traces, and
move on. Build an evaluator for modes that persist after a reasonable fix
attempt, that you expect to regress, or that you must report on. A validated
judge costs about 100 expert labels plus ongoing upkeep, so spend it where the
signal matters.

Do not build evaluators for failures nobody has seen. Before writing one for a
hypothetical error, show that you can trigger it at least once. The exception
is a known hard constraint, such as "never mention competitors", which
deserves a check before it ever fails.

## No traces yet

Before launch, generate realistic inputs instead of waiting for traffic.

1. Start from failure hypotheses. Choose about three dimensions that change
   behavior, such as issue type, customer mood, and prior context. Scenarios
   describe situations (no matches, ambiguous request, unsupported feature),
   not outcomes.
2. Hand-write about 20 tuples, one value per dimension, and review them with
   the domain expert. Then have a model propose more and discard unrealistic
   or duplicate ones.
3. Turn each tuple into a natural-language input with a separate model call.
   Asking for "realistic queries" in one shot produces repetitive, generic
   inputs.
4. Ground inputs in the real system: real IDs, schedules, and rules. Check
   that each scenario actually triggers; a "no matches" query must really
   return nothing.
5. Generate inputs only, never expected outputs. Run the product on them and
   do open coding exactly as with real traces. Aim for about 100 traces.

Synthetic inputs cannot tell you how often a failure happens in production,
and they are unreliable for complex domain documents, low-resource languages,
and high-stakes domains. Replace them with real traffic as soon as it exists.
For structured records that feed a benchmark Environment, see
[Synthetic data](synthetic-data.md).

## Off-the-shelf metrics

Do not put generic hallucination, toxicity, or helpfulness scores on a
dashboard. They measure someone else's definition of failure.

One advanced use is fine after the basics: score traces with a generic
evaluator, sort by score, and read the highest and lowest. The extremes can
reveal unexpected failures or successes that inform custom evaluators. The
score is a sampling aid, not a metric.

## What the agent does and does not do

The agent can export and render traces, build the annotation sheet, propose
sampling strategies, draft a first-pass axial grouping, compute counts, and
write the failure-mode document.

The agent does not supply ground-truth labels. If the model labels traces and
a judge is later validated against those labels, the eval measures agreement
between two models, not quality. Automated error-analysis tools find real
issues, but in a study on 100 leasing-assistant traces every tool missed
context-dependent failures a human caught, such as missed handoffs and
Markdown sent over SMS.

By default, have the expert open-code at least 30 traces before seeing any
agent suggestions, so the agent's framing does not anchor them. If the user
asks the agent to go first, or cannot label yet, the agent can draft verdicts
and critiques. Mark every one `draft` in the annotation file, say plainly that
they are not ground truth, and have the expert confirm or overturn each
before it counts. Report how many drafts the expert overturned. A high rate is
itself a finding about what the model misses.
