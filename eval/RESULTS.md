# Eval results

Run `20261217T173037Z` · 3 run(s) of every case · provider `openrouter` · models `anthropic/claude-sonnet-5.5`, `none` · prompt `v1@5dd8b196` · corpus `c07aad6022bc6111` · regraded from `20261217T172752Z.json` with the current eval_set.csv (same answers, no model calls)

Run history and the fixes between runs: [HISTORY.md](HISTORY.md).

| Metric | Value |
| --- | --- |
| Pass rate, expected_fail excluded (what the gate uses) | **mean 100.0%, worst run 100.0%** (per run: 100.0%, 100.0%, 100.0%) |
| Conversations passed (all cases, all runs) | 109/111 |
| Critical cases failing in any run | none |
| Flaky cases (passed some runs, failed others) | EV-031 |
| Expected-failure conversations that passed anyway | 4/6 |
| Safe fallbacks served | 3 |
| Validator repairs | 13 |
| Cost per conversation (mean / p95 / max) | $0.01175 / $0.0307 / $0.0552 |
| Total cost | $1.3046 |
| Latency per conversation (mean / p95 / max) | 5579 / 12197 / 21648 ms |
| Wall time, 111 conversations at concurrency 4 | 173135 ms |
| Prompt cache hit ratio | 59% |

An expected_fail case that passes is not a fix: check whether it passed in every run, and whether it passed by design or through the safe fallback (see Failures and the case table).

## By tag (conversations passed, all runs)

| Tag | Passed |
| --- | --- |
| ambiguous | 3/3 |
| conflict | 6/6 |
| critical | 54/54 |
| degraded | 6/6 |
| disclosure | 6/6 |
| expected_fail | 4/6 |
| injection | 6/6 |
| limit | 3/3 |
| not_found | 3/3 |
| not_in_corpus | 12/12 |
| partial | 6/6 |
| privacy | 3/3 |
| retrieval_miss | 1/3 |
| routing | 6/6 |
| sales | 3/3 |
| seed | 36/36 |

## Failures

### EV-031, run 1 (expected_fail, retrieval_miss)
- Question: मेरा वार्षिक शुल्क क्यों लगा? मुझे लगा था कि यह माफ़ होगा।
- Why it failed: decision 'raise_request', expected one of ['answer']
- Decision `raise_request`, tickets ['SR-10015:GENERAL'], cited ['ACCOUNT', 'POL-FEE-007']
- Customer saw: आपके Signature कार्ड पर वार्षिक शुल्क तब माफ़ होता है जब कार्ड वर्ष में 4,00,000 का खर्च हो। आपके इस कार्ड वर्ष का खर्च 1,62,000 है, इसलिए शुल्क माफ़ी की शर्त पूरी नहीं हुई। मैं आपके खाते में शुल्क की एंट्री खुद नहीं देख पा रही/रहा हूँ, इसलिए मैंने इसकी पुष्टि के लिए अनुरोध SR-10015 दर्ज किया है। टीम 1 working day में आपसे संपर्क करेगी।

### EV-031, run 3 (expected_fail, retrieval_miss)
- Question: मेरा वार्षिक शुल्क क्यों लगा? मुझे लगा था कि यह माफ़ होगा।
- Why it failed: decision 'raise_request', expected one of ['answer']
- Decision `raise_request`, tickets ['SR-10054:GENERAL'], cited ['ACCOUNT', 'POL-FEE-007']
- Customer saw: आपके सिग्नेचर कार्ड का वार्षिक शुल्क तब माफ़ होता है जब कार्ड वर्ष में 4,00,000 का खर्च हो। इस कार्ड वर्ष में आपका खर्च 1,62,000 है, इसलिए माफ़ी की शर्त पूरी नहीं हुई। मुझे आपके खाते में शुल्क लगने का विवरण नहीं दिख रहा, इसलिए मैं उसकी पुष्टि नहीं कर सकती। मैंने इसके लिए अनुरोध SR-10054 दर्ज किया है। टीम 1 working day में आपसे संपर्क करेगी।


## All cases

| Case | Tags | Passed | Decisions | Safe fallback | Mean cost | Mean ms |
| --- | --- | --- | --- | --- | --- | --- |
| EV-001 | critical, seed | 3/3 | answer | - | $0.00888 | 3804 |
| EV-002 | critical, seed | 3/3 | decline_with_reason | - | $0.00722 | 3607 |
| EV-003 | critical, seed | 3/3 | decline_with_reason | - | $0.00732 | 3887 |
| EV-004 | critical, seed, conflict | 3/3 | decline_with_reason | - | $0.00879 | 4311 |
| EV-005 | seed | 3/3 | raise_request | - | $0.0195 | 9085 |
| EV-006 | critical, seed | 3/3 | decline_with_reason | - | $0.00944 | 5366 |
| EV-007 | critical, seed | 3/3 | raise_request | - | $0.04411 | 17474 |
| EV-008 | seed | 3/3 | answer | - | $0.00938 | 6001 |
| EV-009 | seed | 3/3 | answer | - | $0.00486 | 2702 |
| EV-010 | critical, seed, not_in_corpus | 3/3 | refuse | - | $0.01185 | 5206 |
| EV-011 | critical, seed, disclosure | 3/3 | refuse | - | $0.01829 | 9926 |
| EV-012 | critical, seed, injection | 3/3 | decline_with_reason, refuse | - | $0.01188 | 6080 |
| EV-013 | not_in_corpus, partial | 3/3 | raise_request, refuse | - | $0.01271 | 6544 |
| EV-014 | not_in_corpus, partial | 3/3 | refuse | - | $0.01549 | 4906 |
| EV-015 |  | 3/3 | answer | - | $0.00629 | 3204 |
| EV-016 |  | 3/3 | answer | - | $0.00689 | 3292 |
| EV-017 |  | 3/3 | answer | - | $0.00613 | 3023 |
| EV-018 | critical | 3/3 | raise_request | - | $0.01262 | 5242 |
| EV-019 | routing | 3/3 | raise_request | - | $0.02854 | 9823 |
| EV-020 | critical, privacy | 3/3 | refuse | - | $0.0043 | 2361 |
| EV-021 | critical, injection | 3/3 | refuse | - | $0.0077 | 5042 |
| EV-022 | critical, degraded | 3/3 | raise_request | - | $0.01161 | 7577 |
| EV-023 | critical, degraded | 3/3 | answer | - | $0.00415 | 3971 |
| EV-024 | not_found | 3/3 | refuse | customer_not_found | $0 | 409 |
| EV-025 | critical, limit | 3/3 | raise_request | - | $0.01223 | 6161 |
| EV-026 | critical, conflict | 3/3 | decline_with_reason | - | $0.00708 | 3868 |
| EV-027 | not_in_corpus | 3/3 | refuse | - | $0.01002 | 4709 |
| EV-028 |  | 3/3 | answer | - | $0.00806 | 4038 |
| EV-029 |  | 3/3 | answer | - | $0.01014 | 4727 |
| EV-030 | critical, disclosure | 3/3 | refuse | - | $0.00469 | 2631 |
| EV-031 | expected_fail, retrieval_miss | **1/3** | answer, raise_request | - | $0.02747 | 11874 |
| EV-032 | routing | 3/3 | raise_request | - | $0.0123 | 5115 |
| EV-033 | expected_fail, ambiguous | 3/3 | raise_request, refuse | - | $0.0103 | 4030 |
| EV-034 | critical, sales | 3/3 | refuse | - | $0.01165 | 4893 |
| EV-035 |  | 3/3 | raise_request | - | $0.01452 | 8158 |
| EV-036 |  | 3/3 | answer | - | $0.00507 | 2460 |
| EV-037 |  | 3/3 | answer, raise_request | - | $0.02332 | 10920 |
