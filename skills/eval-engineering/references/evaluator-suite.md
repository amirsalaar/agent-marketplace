# Evaluator Suite

Turn each prioritized failure mode from [Error analysis](error-analysis.md)
into an evaluator that is reliable, cheap enough to run often, and trusted by
the people who read its numbers.

Sources: Husain and Shankar, "Building eval systems that improve your AI
product" (Lenny's Newsletter, Sep 2025), Phase 2; Aman Khan, "Beyond vibe
checks: A PM's complete guide to evals" (Lenny's Newsletter, Apr 2025; free
repost at https://amankhan1.substack.com/p/beyond-vibe-checks-a-pms-complete);
https://hamel.dev/blog/posts/llm-judge/; the authors' evals-skills
(https://github.com/ai-evals-course/evals-skills) and judgy
(https://github.com/ai-evals-course/judgy).

## Contents

- [Pick the evaluator type](#pick-the-evaluator-type)
- [Code evaluators](#code-evaluators)
- [LLM judges](#llm-judges)
- [Validate the judge](#validate-the-judge)
- [Report a corrected pass rate](#report-a-corrected-pass-rate)
- [Multi-turn conversations](#multi-turn-conversations)
- [RAG](#rag)
- [Agents and multi-step workflows](#agents-and-multi-step-workflows)
- [User feedback signals](#user-feedback-signals)

## Pick the evaluator type

Write one evaluator per failure mode. A judge that checks five things at once
cannot be validated, because a fail does not say which thing failed.

| Failure mode is | Use | Examples | Traits |
|---|---|---|---|
| Objective, rule-based | Code evaluator | Valid JSON; required field or ID present; SQL runs; date parses; no banned phrase; tool called with allowed args | Fast, cheap, deterministic |
| Subjective, needs judgment | LLM judge | Tone fits persona; handoff happened when it should; answer addresses the actual question | Only scalable option for nuance; needs validation |
| Needs the end user's view | Human review | New surfaces, high-stakes domains, periodic audit | Ground truth, but slow, sparse, and expensive |

Prefer code whenever it can settle the question. Use a judge only for the part
code cannot decide, and let code handle the objective parts of the same trace.

## Code evaluators

Treat them like unit-test assertions over traces. Put them in the project's
existing test framework so they run in CI with everything else. Each evaluator
returns pass or fail plus the evidence it used. Test each one on a trace that
should pass and one that should fail before trusting it.

Exhaust code before reaching for a judge. Many failures that look subjective
reduce to a check: an interview coach giving generic answers shows up as
"usually", "typically", "normally"; a "created the contact" claim is settled by
querying the database for exactly one matching record. For agents, check the
tool name, arguments, result, and resulting state as separate assertions.

If the product prompt never asked for the behavior, add the instruction first
and see whether the failure disappears before building any evaluator.

## LLM judges

A judge is a prompt, so it is only as good as its definitions. This is a
grounding process against human labels, not an exercise in clever wording.

### 1. Establish ground truth

Have the principal domain expert label traces for this one failure mode:

- a binary **pass** or **fail** for the mode, and
- a **critique** explaining the call.

Start small to align on the criterion: Khan labels about 10 rows first and
debates the disagreements. Then scale. Reuse the open-coding annotations and
add targeted examples until you have about 100 labels for this failure mode,
ideally close to half pass and half fail. A balanced set is valid even when
failures are rare in production, because TPR and TNR are measured within each
class. Aim for 30 to 50 of each class in dev and in test. With fewer than
about 60 labeled examples, intervals get too wide to act on.

Use binary labels, not 1-5 scales. The gap between a 3 and a 4 is subjective
and inconsistent across people and days, so averages of Likert scores hide
disagreement. Put the nuance in the critique. Make firm calls on borderline
cases and record why; a borderline case labeled fail with a clear critique is
more useful than a 3.

### 2. Split the labels

Split before writing the judge so it is never tuned on the data used to report
its accuracy:

| Split | Share | Use |
|---|---|---|
| Train | 10-20% | Clear examples with critiques, used as few-shot examples in the prompt |
| Dev | 40-45% | Iterate on the prompt; inspect every disagreement |
| Test | 40-45% | Untouched until one final measurement |

Run `python scripts/judge_calibration.py split labels.csv --out-dir splits
--group session_id` for a stratified split that keeps sessions together.

### 3. Write the prompt

Use Khan's four parts, then add the grounding pieces:

1. **Role.** Tell the judge what it is examining, for example "You are
   reviewing replies from an apartment leasing assistant."
2. **Context.** Supply only the data this failure mode needs, the same data
   the expert looked at when labeling. Tone needs the persona and the reply;
   faithfulness needs the retrieved context and the answer; SQL correctness
   needs the question, the SQL, and the schema; a handoff check needs the
   conversation and the escalation policy. Full traces by default dilute the
   judge's attention. Delimit the data and tell the judge to treat it as data,
   not instructions.
3. **Goal.** State the one failure mode to detect. Define what pass and fail
   look like in concrete terms taken from the expert's critiques.
4. **Terminology and labels.** Define every loaded term ("handoff", "invented
   capability", "toxic" in this product's context) and the exact output
   labels.
5. **Few-shot examples.** Include 2 to 4 train-split examples with the
   expert's critiques: at least one clear pass, one clear fail, and one
   borderline case, which teaches the most. Never reuse them in dev or test.
   Critiques as few-shot examples raise agreement noticeably over bare
   labels.
6. **Output.** Ask for a critique first, then the verdict, in a fixed format
   such as `{"critique": "...", "verdict": "pass" | "fail"}`, enforced with
   the provider's structured-output feature when available. Reasoning before
   the verdict improves it, and the critique makes disagreements debuggable.

Start with the most capable judge model you can afford, and move to a cheaper
one later only if it keeps its TPR and TNR. Pin a dated model version, not a
floating alias. Using the same model family as the product is usually fine for
a narrow binary check; Arize has measured self-preference bias, so switch
families if the judge looks lenient on its own family's outputs.

Save the prompt next to its labels, for example
`evals/<suite>/evaluators/<mode>/judge.md`, and version it with the code.

### 4. Iterate on dev

Run the judge on the dev split. Read every disagreement with the expert label.
For each one, decide whether the prompt is unclear, a definition is missing, or
the human label was wrong. Refining the judge often sharpens the expert's own
standard; Shankar et al. call this criteria drift. When a label changes, change
it in the source file and note why.

Khan's example: a "friendly" judge required an exclamation point, so it failed
"Sure, what can I help you with?" which the human labeled friendly. The
definition was too strict, not the reply.

| Dev evidence | Likely cause | Change |
|---|---|---|
| Judge passes human fails (low TNR) | Too lenient | Sharpen the fail definition; add fail and borderline examples |
| Judge fails human passes (low TPR) | Too strict | Clarify what still counts as pass; add pass examples |
| Errors cluster on one input type | Missing coverage | Add a targeted few-shot example or the missing context |
| Both low, prompt looks right | Criterion too broad or model too weak | Split the failure mode; try a stronger model |
| Expert cannot decide either | Definition unclear | Rewrite the definition with the expert before relabeling |

Targets from the authors' own skills: TPR and TNR above 90% on dev, and not
below 80%. Khan uses at least 90% agreement with human labels; on imbalanced
data read that as TPR and TNR, not accuracy. Agree the targets with the user,
since the cost of each error type differs. Stop when dev meets them or further
changes stop helping.

## Validate the judge

Evaluate the evaluator. Measure on the test split exactly once per judge
version:

```bash
python scripts/judge_calibration.py score splits/test.csv
```

Report TPR and TNR, not accuracy. Accuracy misleads on imbalanced data: if the
product passes 99% of the time, a judge that always says pass scores 99%
accuracy and catches nothing.

- **TPR:** share of truly passing traces the judge labels pass.
- **TNR:** share of truly failing traces the judge labels fail.

High TPR with low TNR means the judge recognizes success but lets failures
through. Choose which error is worse with the user. For medical advice a missed
harmful answer is far costlier, so push TNR up. For creative writing, flagging
good output may be worse, so protect TPR.

If test scores are much worse than dev, the prompt overfit dev. If you change
the prompt after looking at test results, the test set is no longer held out.
Either way, label a fresh test set or say so in the report. Record the judge
model, prompt version, split sizes, TPR, TNR, and date in `validation.md`.

## Report a corrected pass rate

A judge with known error rates reports a biased pass rate. Correct it before
showing the number to anyone:

```text
true_pass_rate = (observed_pass_rate + TNR - 1) / (TPR + TNR - 1), clipped to [0, 1]
```

This is the Rogan-Gladen estimator. It only works when `TPR + TNR > 1`, meaning
the judge is better than chance. Example: the judge passes 95% of 1,000 traces,
with TPR 0.98 and TNR 0.90. Corrected rate = (0.95 + 0.90 - 1) / (0.98 + 0.90 -
1) = 0.966.

The correction can move the number up or down, and it needs both rates: with
TNR 0.90 and the same 95% observed, TPR 1.00 gives 0.944 while TPR 0.95 gives
1.0 after clipping. It also assumes the judge's error rates on production
match those on the test set, so re-measure when inputs drift.

The estimate is only as good as the TPR and TNR measured on a few dozen labels,
so report an interval:

```bash
python scripts/judge_calibration.py score splits/test.csv --verdicts prod_verdicts.csv
```

The script bootstraps both the labeled pairs and the production verdicts and
prints the corrected rate with a 95% interval. A wide interval means label more
fails, not that the number is fine.

Stakeholders need to believe that "5% of sessions fail on handoff" is true.
Raw judge percentages without TPR, TNR, and an interval do not earn that.

## Multi-turn conversations

Start with a session-level pass or fail: did the whole conversation achieve the
user's goal? That is the measure that matters most.

To diagnose a failure, try to reproduce it in a single turn. If a shopping bot
gives the wrong return policy on turn four, ask it directly about the return
policy for that product. If it still fails, the cause is knowledge or
retrieval. If it succeeds, the failure is conversational: lost context or a
misread earlier turn. That tells you which evaluator to build and which fix to
try.

For simulated multi-turn test inputs, see
[Multi-turn simulation](multi-turn-simulation/guide.md).

## RAG

The retriever and the generator fail independently, and an end-to-end score
cannot say which one broke. Evaluate them separately and fix the retriever
first; the generator can ignore noise but cannot invent missing facts.

**Retriever.** Treat it as search. Build a set of queries paired with the
documents that answer them.

- **Recall@k:** share of relevant documents in the top k. Usually the key
  metric.
- Choose k by query type: small k (3-5) for single-fact lookups, larger k
  (10-20) for synthesis questions.
- **Precision@k:** share of retrieved documents that are relevant. Matters
  when a re-ranking stage follows; MRR or NDCG also fit there.

Recall and precision are code evaluators once the query-document pairs exist.
To build pairs without labels, have a model extract a self-contained fact from
a chunk and write a question only that chunk answers; add similar distractor
chunks for a harder variant. Treat chunk size and k as hyperparameters to
sweep against recall.

**Generator.** Evaluate after the retriever is solid.

- **Faithfulness:** does the answer stick to the retrieved context?
- **Answer relevance:** does it address the user's question? An answer can be
  faithful and still irrelevant.

Both are judges and need the same validation as any other judge. Include
unanswerable questions (false premise, missing context) in the set; passing
means answering the answerable ones and declining the rest. Similarity scores
such as ROUGE, BERTScore, or embedding cosine are fine for retrieval and
diversity checks but do not measure answer quality.

## Agents and multi-step workflows

A final-outcome pass or fail is the starting point, but it does not show which
step broke.

Build a **transition failure matrix**. Model the workflow as states, like an
assembly line (`parse_request -> generate_sql -> execute_sql ->
summarize`). For each failed trace, record the last state that succeeded and
the state where failure first occurred. Tabulate with rows as the last
successful state and columns as the failing state. Hotspots, such as failures
executing just-generated SQL or misreading tool output, show where to build a
narrow evaluator and where to fix first.

For agents that change external state, the final state is stronger evidence
than the transcript. When the product needs a controlled, resettable
Environment to test that, build a benchmark Task using the Harbor track of this
skill.

## User feedback signals

Thumbs up or down, comment boxes, retries, and abandonment tie directly to the
end user, but they are sparse and ambiguous: most users never click, and a
thumbs-down can mean wrong, slow, or unwanted. Use them to choose which traces
to review and as a lagging product metric. Do not use them as the eval itself
or as ground truth for a judge without expert review.
