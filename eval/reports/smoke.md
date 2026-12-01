# Evaluation: smoke

- Benchmark `smoke_claims.jsonl` (dev split) at eval 0.4.0: 10 texts, 14 labelled claims, 13 extracted.
- App 0.10.0, catalog 0.10.0, tolerances v7.
- Providers: each step's preference list (extract: groq-gpt-oss-20b/openai/gpt-oss-20b; match: groq-gpt-oss-120b/openai/gpt-oss-120b; plan: groq-gpt-oss-120b/openai/gpt-oss-120b; explain: groq-gpt-oss-20b/openai/gpt-oss-20b; baseline: groq-gpt-oss-120b/openai/gpt-oss-120b). Run 2026-12-01 10:37 UTC.

> **1 of 14 claims are left out of the accuracy figures**: 0 in 0 text(s) the router could not serve, 1 whose data source did not answer. An outage is not a wrong answer, but a run with many of them says little.

## Per step

| Step | Metric | Result |
| --- | --- | --- |
| Extraction | Precision (extracted claims that are labelled) | 100.0% (13/13) |
|  | Recall (labelled claims found) | 92.9% (13/14) |
|  | Place right | 100.0% (13/13) |
|  | Start right | 100.0% (13/13) |
|  | End right | 92.3% (12/13) |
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

- 74 model calls (23 failed), 5.29 per claim; 65574 prompt and 27127 completion tokens.
- 356.4 s in all: 25.46 s per claim; per text median 31.72 s, 95th percentile 99.39 s.
- Source series: 15 requests, 7 served from the cache (47%). The answer cache is not used in a run.

| Step | Provider | Model | Calls | Failed | Tokens | Mean latency |
| --- | --- | --- | --- | --- | --- | --- |
| explain | groq-gpt-oss-20b | openai/gpt-oss-20b | 26 | 11 | 14934 | 422 ms |
| extract | groq-gpt-oss-20b | openai/gpt-oss-20b | 19 | 8 | 36787 | 990 ms |
| match | groq-gpt-oss-120b | openai/gpt-oss-120b | 12 | 4 | 10765 | 765 ms |
| plan | groq-gpt-oss-120b | openai/gpt-oss-120b | 17 | 0 | 30215 | 1236 ms |
