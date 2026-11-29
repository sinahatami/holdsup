# Evaluation: smoke

- Benchmark `smoke_claims.jsonl` (dev split) at eval 0.3.0: 10 texts, 14 labelled claims, 13 extracted.
- App 0.9.0, catalog 0.9.0, tolerances v7.
- Providers: each step's preference list (extract: groq-gpt-oss-20b/openai/gpt-oss-20b; match: groq-gpt-oss-120b/openai/gpt-oss-120b; plan: groq-gpt-oss-120b/openai/gpt-oss-120b; explain: groq-gpt-oss-20b/openai/gpt-oss-20b; baseline: groq-gpt-oss-120b/openai/gpt-oss-120b). Run 2026-11-29 23:26 UTC.

> **1 of 14 claims are left out of the accuracy figures**: 0 in 0 text(s) the router could not serve, 1 whose data source did not answer. An outage is not a wrong answer, but a run with many of them says little.

## Per step

| Step | Metric | Result |
| --- | --- | --- |
| Extraction | Precision (extracted claims that are labelled) | 100.0% (13/13) |
|  | Recall (labelled claims found) | 92.9% (13/14) |
|  | Place right | 100.0% (13/13) |
|  | Start right | 100.0% (13/13) |
|  | End right | 84.6% (11/13) |
| Matching | Top-1 (the labelled statistic picked) | 92.3% (12/13) |
|  | Recall@8 of the search alone | 100.0% (13/13) |
| Verdict | Accuracy, end to end | 84.6% (11/13) |
|  | Accuracy, claims the extractor found | 91.7% (11/12) |
| Explanation | No invented numbers (of model explanations) | 91.7% (11/12) |

## Verdicts: expected (rows) against answered (columns)

| expected \ answered | supported | supported_framing_matters | not_supported | partly_supported | cant_check | missed | right |
| --- | --- | --- | --- | --- | --- | --- | --- |
| supported | 6 | 0 | 0 | 0 | 0 | 0 | 100.0% (6/6) |
| supported_framing_matters | 0 | 0 | 0 | 0 | 0 | 0 | n/a |
| not_supported | 0 | 0 | 5 | 1 | 0 | 0 | 83.3% (5/6) |
| partly_supported | 0 | 0 | 0 | 0 | 0 | 1 | 0.0% (0/1) |
| cant_check | 0 | 0 | 0 | 0 | 0 | 0 | n/a |

## Wrong verdicts

First step that went wrong: verdict 1, extract 1.

| Claim | Expected | Answered | Broke at | Why |
| --- | --- | --- | --- | --- |
| c001#1 | not_supported | partly_supported | verdict | Holds for end value; not for assertion, start value. |
| c001#2 | partly_supported | missed | extract |  |

## Cost

- 65 model calls (17 failed), 4.64 per claim; 61243 prompt and 25558 completion tokens.
- 207.8 s in all: 14.84 s per claim; per text median 19.57 s, 95th percentile 43.9 s.
- Source series: 14 requests, 6 served from the cache (43%). The answer cache is not used in a run.

| Step | Provider | Model | Calls | Failed | Tokens | Mean latency |
| --- | --- | --- | --- | --- | --- | --- |
| explain | groq-gpt-oss-20b | openai/gpt-oss-20b | 21 | 6 | 17324 | 589 ms |
| extract | groq-gpt-oss-20b | openai/gpt-oss-20b | 18 | 8 | 31050 | 657 ms |
| match | groq-gpt-oss-120b | openai/gpt-oss-120b | 8 | 1 | 9321 | 661 ms |
| plan | groq-gpt-oss-120b | openai/gpt-oss-120b | 18 | 2 | 29106 | 1152 ms |
