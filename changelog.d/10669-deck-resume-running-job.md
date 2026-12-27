- **`klt sim --resume` of a deck list no longer pays for a second job while the
  first is still running** (#10669). On `batch`, every deck without a
  completion record was submitted again, even when a job from an earlier run
  was still working on it, so repeating the command bought another job each
  time. A deck-list run now records its jobs and a digest of each deck's
  inputs (`deck_inputs`) in `batch-receipt.json` (one job) or
  `batch-shards.json` (a split run). `--resume` waits for a job that is running
  or whose status cannot be read, collects one that has ended, and submits only
  the decks no job may still return. An edited deck is submitted while the
  others stay with their job, also when an older klt recorded the job without
  digests: they are then computed from the inputs the job uploaded. If a job
  cannot be looked up at all, or a job record cannot be read, the resume is
  refused and nothing is submitted. A job is recorded before it is launched
  (with `--submit-only` too, also without `-o`), and earlier jobs are kept in
  `batch-deck-jobs.json`. A changed worker setting such as
  `options.ngspice_init` is submitted again. A job that may still be running
  when the client stops waiting keeps its `batch.max_concurrent_jobs` slot,
  also on a run without `--resume`, as does the job of a deck edited since;
  decks left without one carry `batch_concurrency_held`. A `--batch-set --report-out` naming a member's job
  record is refused before anything is launched.
  `--resume` also refuses a job recorded under another prefix, bucket, region
  or profile, a running job whose uploaded inputs are incomplete, and a report
  or deck directory that would replace a job record. The job of an older
  blocking run is found through its `-o` `report.json`.
  The rule also holds for each member of `--batch-set`.
