# Eval results

**Not yet run against a live model.** No API key was available while the code was written,
so no pass rate is claimed here.

To produce this file:

```bash
python eval/run_eval.py --write-baseline   # runs all 37 cases, writes this file and eval/baseline.json
```

`eval/run_eval.py` overwrites this file with the pass rate, the critical-case pass rate, the
per-tag breakdown, cost and latency per conversation, the cache hit ratio, and every failure
with what the customer saw.
