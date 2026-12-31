- After a capacity refusal, a successful `klt sim --submit-only -o DIR` retry
  refreshes `DIR/report.json` with the current job IDs and submission status.
  The implicit report omits fleet bucket details and preserves collected
  results when a split submission is replayed (#12371).
