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
  its own worker, which requires queued-only withdrawal from the provisioner
  (`cancel-queued`) before submitting the request again, up to `N` more times
  with doubling backoff, announcing each pass on stderr (`klt sim: <request>: batch job
  <id> did not launch within <N>s (still pending); cancelled <id> and
  re-submitting the member (retry 1 of 3) in 5s`). The entry carries
  `capacity_retries` when any pass was spent, whether the member then
  finished or not. A poll timeout retries a confirmed pending job past its
  launch budget, even between scheduler polls. All withdrawal paths confirm
  current job state and the absence of a live instance in the fleet inventory,
  preserving a successful launch during boot. The submit receipt or shard map
  records `allocation_confirmed` for a job whose launch summary or fleet
  inventory confirmed an instance. A resumed member keeps that job even if
  the next inventory omits it. This also covers sharded retries and
  `--submit-only`. A final confirmed pending job
  reports `not_launched` when retry passes are exhausted, regardless of
  scheduler timing.
  A refused queued-only withdrawal keeps the outstanding job IDs for
  recovery. A provisioner without `cancel-queued` (its parser answers
  `unknown argument`; error code `batch_cancel_unsupported`; the fleet side is
  tracked in #10053) makes the stall retry client groundwork only: a capacity
  refusal raised by the run still re-submits the member as before, leaving
  the refused job queued, and a returned refusal or poll timeout keeps its
  job IDs, with a notice on stderr either way. The recovery message says
  `--capacity-retries` withdraws the job itself only against a provisioner
  that supports it. A re-attached job's allocation evidence is checked before
  every paid launch attempt, including after a refusal's backoff and after
  waiting for a subprocess slot. Re-submission of split decks or corners
  preserves collected sibling results and dispatches only unfinished units,
  and only for the request and input bytes those results came from: a changed
  worker-visible option such as `options.ngspice_init`, or a deck file edited
  after the identity check but before upload (verified on the staged copy that
  is uploaded), ends the retry with `resume_fingerprint_mismatch` before
  anything is submitted.
  Manual cleanup of a previous capacity-refused job on an older provisioner
  leaves later retry passes available. An interruption during backoff leaves
  the retry unspent. A capacity code raised by the run cancels the job the
  refused launch left queued the same way. When the set closes a member,
  queued shards stop before publishing a job or launching it, including with
  retries disabled. If a descriptor upload is already in flight, its job ID
  stays in the final entry and manifest. The refusal names
  `klt sim --cancel <job id>` followed by a fresh submit and keeps
  `--job-status <job id>`. See
  `docs/cli/sim.md`, "Submitting a set of requests".
