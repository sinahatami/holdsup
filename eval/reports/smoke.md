# Evaluation: smoke

- Benchmark `smoke_claims.jsonl` (dev split) at eval 0.5.0: 15 texts, 19 labelled claims, 17 extracted.
- App 0.10.0, catalog 0.10.0, tolerances v7.
- Providers: each step's preference list (extract: groq-gpt-oss-20b/openai/gpt-oss-20b; match: groq-gpt-oss-120b/openai/gpt-oss-120b; plan: groq-gpt-oss-120b/openai/gpt-oss-120b; explain: groq-gpt-oss-20b/openai/gpt-oss-20b; baseline: groq-gpt-oss-120b/openai/gpt-oss-120b). Run 2026-12-01 15:20 UTC.

## Per step

| Step | Metric | Result |
| --- | --- | --- |
| Extraction | Precision (extracted claims that are labelled) | 100.0% (17/17) |
|  | Recall (labelled claims found) | 89.5% (17/19) |
|  | Place right | 100.0% (17/17) |
|  | Start right | 88.2% (15/17) |
|  | End right | 82.3% (14/17) |
| Matching | Top-1 (the labelled statistic picked) | 94.1% (16/17) |
|  | Recall@8 of the search alone | 100.0% (17/17) |
| Verdict | Accuracy, end to end | 79.0% (15/19) |
|  | Accuracy, claims the extractor found | 88.2% (15/17) |
| Explanation | No invented numbers (of model explanations) | 88.2% (15/17) |

## Verdicts: expected (rows) against answered (columns)

| expected \ answered | supported | supported_framing_matters | not_supported | partly_supported | cant_check | missed | right |
| --- | --- | --- | --- | --- | --- | --- | --- |
| supported | 6 | 0 | 0 | 0 | 0 | 1 | 85.7% (6/7) |
| supported_framing_matters | 1 | 4 | 0 | 0 | 0 | 0 | 80.0% (4/5) |
| not_supported | 0 | 0 | 5 | 1 | 0 | 0 | 83.3% (5/6) |
| partly_supported | 0 | 0 | 0 | 0 | 0 | 1 | 0.0% (0/1) |
| cant_check | 0 | 0 | 0 | 0 | 0 | 0 | n/a |

## Wrong verdicts

First step that went wrong: extract 3, verdict 1.

| Claim | Expected | Answered | Broke at | Why |
| --- | --- | --- | --- | --- |
| c001#1 | not_supported | partly_supported | verdict | Holds for end value; not for assertion, start value. |
| c001#2 | partly_supported | missed | extract |  |
| c007#2 | supported | missed | extract |  |
| e142#1 | supported_framing_matters | supported | extract | Holds within tolerance. |

## Cost

- 103 model calls (41 failed), 5.42 per claim; 81741 prompt and 32422 completion tokens.
- 508.7 s in all: 26.77 s per claim; per text median 29.3 s, 95th percentile 73.31 s.
- Source series: 19 requests, 6 served from the cache (32%). The answer cache is not used in a run.

| Step | Provider | Model | Calls | Failed | Tokens | Mean latency |
| --- | --- | --- | --- | --- | --- | --- |
| explain | groq-gpt-oss-20b | openai/gpt-oss-20b | 39 | 19 | 21326 | 515 ms |
| extract | groq-gpt-oss-20b | openai/gpt-oss-20b | 37 | 22 | 48030 | 833 ms |
| match | groq-gpt-oss-120b | openai/gpt-oss-120b | 6 | 0 | 8008 | 2011 ms |
| plan | groq-gpt-oss-120b | openai/gpt-oss-120b | 21 | 0 | 36799 | 1562 ms |
