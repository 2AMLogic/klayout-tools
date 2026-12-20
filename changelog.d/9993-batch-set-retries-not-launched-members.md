- **`klt sim --batch-set` re-submits a member whose launch waited out
  `--wait-for-capacity`, cancelling the stuck job first, and its
  `not_launched` message names the recovery that runs** (#9993; additive -- a
  new optional `requests[].capacity_retries`, stderr lines, no
  `schema_version` bump). A member whose job was accepted but stayed
  `pending` past the whole budget ended `not_launched` even with
  `--capacity-retries N`: that flag re-submitted only a request whose run
  raised `batch_no_capacity` / `batch_concurrency_cap`, and on a saturated
  fleet the set's scan saw the stall first. It is the same refusal, and is
  now treated the same way: with a pass to spend the member is handed back to
  its own worker, which cancels the job left queued through `klt sim
  --cancel`'s path (the fleet's cancel verb reaches a queued job since
  2am#8954) and submits the request again, up to `N` more times with doubling
  backoff, announcing each pass on stderr (`klt sim: <request>: batch job
  <id> did not launch within <N>s (still pending); cancelled <id> and
  re-submitting the member (retry 1 of 3) in 5s`). The entry carries
  `capacity_retries` when any pass was spent, whether the member then
  finished or not. A poll timeout retries a confirmed pending job past its
  launch budget, even between scheduler polls. All withdrawal paths confirm
  current job state and the absence of a live instance in the fleet inventory,
  preserving a successful launch during boot. The provisioner's launch
  confirmation is kept in the submit receipt (additive
  `batch-receipt.json` field `allocation_confirmed`), so a `--resume` of the
  same output directory does not withdraw a job that is still booting, and an
  instance an inventory read listed stays confirmed after the harness
  publishes `pending`. A final confirmed pending job
  reports `not_launched` when retry passes are exhausted, regardless of
  scheduler timing.
  A failed cancellation keeps the outstanding
  job IDs for recovery. An interruption during backoff leaves the retry
  unspent. A capacity code raised by the run cancels the job the
  refused launch left queued the same way. When the set closes a member,
  queued shards stop before publishing a job or launching it, including with
  retries disabled. If a descriptor upload is already in flight, its job ID
  stays in the final entry and manifest. The refusal names
  `klt sim --cancel <job id>` followed by a fresh submit and keeps
  `--job-status <job id>`. See
  `docs/cli/sim.md`, "Submitting a set of requests".
