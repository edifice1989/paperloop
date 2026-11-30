# Retry and backoff for the thumbnail worker

**Goal:** every thumbnail job finishes exactly once, even when the image store times out.

## Context

The worker pulls a job, downloads the original, writes three sizes and marks the job done. Today a timeout on any write leaves the job `running` forever, and a restart picks it up again from the first size. During last week's test this produced 41 duplicate uploads for 12 jobs.

The store's `put` is idempotent on the object key, so repeating a finished size is safe. What is not safe is two workers holding the same job.

## Approach

1. Add a `lease_until` timestamp to each job. A worker takes a job only when the lease is empty or in the past, and renews it every 20 s while working.
2. Retry a failed write up to 3 times with waits of 2 s, 8 s and 30 s. Only timeouts and `503` responses are retried.
3. Record each finished size on the job, so a retry skips sizes that already exist.
4. After the third failure, move the job to `dead_letter` with the last error text.

## Files

| File | Change |
|---|---|
| `worker/lease.py` | new: take, renew and release a lease |
| `worker/run.py` | wrap each write in `with_retry` |
| `tests/test_lease.py` | two workers, one job |

## Checks

```bash
pytest tests/test_lease.py -q
python -m worker.run --jobs sample/12-jobs.json --inject-timeouts 0.3
```

Done means: 12 jobs in, 36 objects out, zero duplicates, and the injected timeouts show up as retries in the log.

## Open questions

- Is 20 s the right renewal period if a single large original takes 50 s to download?
- Should the dead-letter list page someone, or is a daily count enough?
