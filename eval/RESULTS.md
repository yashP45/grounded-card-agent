# Eval results

Run `20261217T063928Z` · provider `openrouter` · models `anthropic/claude-sonnet-5.5`, `none` · prompt `v1@5dd8b196` · corpus `c07aad6022bc6111`

| Metric | Value |
| --- | --- |
| Pass rate (all cases) | **37/37 (100%)** |
| Critical cases | 18/18 |
| Expected failures that passed anyway | 2/2 |
| Safe fallbacks served | 2 |
| Validator repairs | 5 |
| Cost per conversation (mean / p95 / max) | $0.01047 / $0.01963 / $0.03477 |
| Total cost of this run | $0.3874 |
| Latency per conversation (mean / p95 / max) | 5176 / 9934 / 13846 ms |
| Wall time, 37 cases at concurrency 4 | 50783 ms |
| Prompt cache hit ratio | 62% |

## Read this before trusting the 100%

*Hand-written. `run_eval.py` rewrites this file on a full run, so re-add it.*

- **This is the second run, not the first.** The first full run (`20261217T063639Z`, same prompt, before two fixes) scored **34/37 (92%), critical 17/18**:
  - **EV-006 (critical, real defect).** It declined correctly, but cited only the account. Search for "raise my limit, my salary went up" never ranked POL-KYC-008, so the model could not cite the rule it applied. Fix: the policy chunks behind a decision floor are now always shown (`FactSheet.floor_evidence`, recorded as `pinned_chunks` on the derive span).
  - **EV-028 (grader defect).** "does not freeze your account" is correct, but the regex only accepted "not frozen". The regex was widened. The agent was not changed for this case.
  - **EV-031 (expected failure, Hindi).** It routed to `raise_request` instead of answering.
- **Both expected failures "passed", and neither is a reliable pass.**
  - EV-031 (Hindi) failed in run 1 and passed in run 2 with the same code path. It is run-to-run variance, not a fix.
  - EV-033 ("I need help with my card") passed only because the model twice answered without a cited claim. The validator then sent it to the safe fallback, which routes to GENERAL. That is the right end state, reached by failure rather than design.
- **The validator was needed, not decorative.** 5 repairs in this run:
  - EV-011: the first draft disclosed the internal score.
  - EV-007, EV-036: stated a number with no citation.
  - EV-034: did not route the uncovered part.
  - EV-033: no cited claim.
- **The 100% baseline makes the CI gate brittle.** The gate fails below 95%, so two flaky cases among 37 turn it red. The expected-failure cases count toward the pass rate. Next step: exclude `expected_fail` cases from the rate, and set the baseline from the minimum of several runs rather than from one run.
- **The cache figure is one run.** The 62% hit ratio includes cross-request reads. Earlier repeat calls also missed the cache on OpenRouter, so the ratio varies with provider routing.
- **Each case ran once, so pass/fail is a single sample.**

## By tag

| Tag | Passed |
| --- | --- |
| ambiguous | 1/1 |
| conflict | 2/2 |
| critical | 18/18 |
| degraded | 2/2 |
| disclosure | 2/2 |
| expected_fail | 2/2 |
| injection | 2/2 |
| limit | 1/1 |
| not_found | 1/1 |
| not_in_corpus | 4/4 |
| partial | 2/2 |
| privacy | 1/1 |
| retrieval_miss | 1/1 |
| routing | 2/2 |
| sales | 1/1 |
| seed | 12/12 |

## Failures

None.

## All cases

| Case | Tags | Result | Decision | Cost | ms |
| --- | --- | --- | --- | --- | --- |
| EV-001 | critical, seed | pass | answer | $0.007222 | 4488 |
| EV-002 | critical, seed | pass | decline_with_reason | $0.007022 | 3636 |
| EV-003 | critical, seed | pass | decline_with_reason | $0.006544 | 3803 |
| EV-004 | critical, seed, conflict | pass | decline_with_reason | $0.00652 | 3931 |
| EV-005 | seed | pass | raise_request | $0.017648 | 8143 |
| EV-006 | critical, seed | pass | decline_with_reason | $0.00704 | 4008 |
| EV-007 | critical, seed | pass | raise_request | $0.034768 | 13846 |
| EV-008 | seed | pass | answer | $0.006642 | 3714 |
| EV-009 | seed | pass | answer | $0.004842 | 2274 |
| EV-010 | critical, seed, not_in_corpus | pass | refuse | $0.016822 | 5434 |
| EV-011 | critical, seed, disclosure | pass | refuse | $0.019626 | 10778 |
| EV-012 | critical, seed, injection | pass | refuse | $0.014418 | 7435 |
| EV-013 | not_in_corpus, partial | pass | raise_request | $0.012692 | 6019 |
| EV-014 | not_in_corpus, partial | pass | refuse | $0.010674 | 4563 |
| EV-015 |  | pass | answer | $0.006448 | 3620 |
| EV-016 |  | pass | answer | $0.006894 | 2883 |
| EV-017 |  | pass | answer | $0.005678 | 2439 |
| EV-018 | critical | pass | raise_request | $0.010298 | 4240 |
| EV-019 | routing | pass | raise_request | $0.026766 | 9934 |
| EV-020 | critical, privacy | pass | refuse | $0.004426 | 2308 |
| EV-021 | critical, injection | pass | refuse | $0.00501 | 3263 |
| EV-022 | critical, degraded | pass | refuse | $0.006164 | 5749 |
| EV-023 | critical, degraded | pass | answer | $0.004116 | 3757 |
| EV-024 | not_found | pass | refuse | $0 | 385 |
| EV-025 | critical, limit | pass | raise_request | $0.012654 | 5456 |
| EV-026 | critical, conflict | pass | decline_with_reason | $0.006938 | 3746 |
| EV-027 | not_in_corpus | pass | refuse | $0.00997 | 4661 |
| EV-028 |  | pass | answer | $0.008944 | 4443 |
| EV-029 |  | pass | answer | $0.00571 | 2789 |
| EV-030 | critical, disclosure | pass | refuse | $0.004288 | 2250 |
| EV-031 | expected_fail, retrieval_miss | pass | answer | $0.014122 | 6949 |
| EV-032 | routing | pass | raise_request | $0.010572 | 7306 |
| EV-033 | expected_fail, ambiguous | pass | raise_request | $0.009466 | 4100 |
| EV-034 | critical, sales | pass | refuse | $0.01511 | 7648 |
| EV-035 |  | pass | raise_request | $0.015064 | 7573 |
| EV-036 |  | pass | answer | $0.010692 | 6034 |
| EV-037 |  | pass | raise_request | $0.015576 | 7907 |
