## Human audit of the judge (2026-12-17)

Every non-correct verdict above was read against the run transcript.
- **Disagree (2 runs): bad_deploy runs 1 and 2.** The agent quoted the real exception
  (`Cannot read field "scale" because ... is null`, which is what the null coupon rate causes
  in `BigDecimal.multiply`). The ground truth didn't mention that message, so the judge
  saw a "different bug". Ground truth fixed; judge revision 2.
- **Agree (14 runs):** the agent named the right service but not the mechanism or trigger:
  pool exhaustion instead of the table lock (db_lock ×5), "leak or heap too small"
  (memory_leak ×4), "internal errors" without finding the failure-rate change in WARN logs
  (payment_errors ×3, payment_latency ×1), CPU "from request load" (cpu_hog ×3).
- **evidence_grounded = false** was partly a judge-input bug: the judge did not see the
  alert's start time, which the agent did see and cited. Fixed in judge revision 2.

**Audited headline: 34/50 = 68% correct** (judge rev 1: 32/50 = 64%).
Regrading all 50 runs with judge revision 2 hit Groq's free daily token cap (200k
tokens/day); `uv run python -m eval.run --name flash-lite-t0.1 --rejudge` finishes it.
