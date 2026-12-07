- **`klt sim --batch-set --retry-interrupted N` resumes a member the fleet's
  Spot reclaim interrupted instead of ending it as a terminal error**
  (#9310, additive -- the set envelope's `schema_version` is unchanged). A
  member whose Spot instance was reclaimed mid-run waited out
  `batch.interrupted_grace_s` (1800 s observed) and then came back
  `status: "error"` with every unobserved unit `batch_job_interrupted`, so a
  programmatic client driving one `klt sim --batch-set` per grid slice had
  to re-run the whole set -- repeating every finished member's work -- or
  re-implement the documented `--attach <batch-shards.json>
  --collect-partial`, then `--resume` sequence itself. `--retry-interrupted N`
  (default `0`, off; a negative value exits `1`) now resumes **that member
  only**, up to `N` more times with doubling backoff (5 s, 10 s, ...): each
  retry is the member's own `--resume` run from the same directory, so it
  re-polls the interrupted job briefly, submits its replacement and reuses
  every finished unit (nothing is re-billed), while the other members and
  their finished reports are untouched. Only `batch_job_interrupted` triggers
  it -- never another error code, never a member the client stopped and
  never a `set_interrupted` entry -- and without `--batch-set` the flag is a
  usage error (exit `2`). The member's entry carries an additive integer
  `interrupted_retries` (present only when at least one was used),
  `set-manifest.json`'s `attempts` counts the retries, and a resume is
  announced on stderr (`klt sim: <request>: job interrupted (Spot
  reclaimed); resuming member (retry 1 of 2) in 5s`). After `N` retries the
  member reports exactly as before and stays resumable; a resume refused for
  capacity goes through `--capacity-retries` as before, the two budgets
  counted separately. See `docs/cli/sim.md` "Submitting a set of requests".
