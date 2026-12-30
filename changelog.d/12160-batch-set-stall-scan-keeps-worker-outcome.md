- **Batch set: a stall scan no longer overwrites a member's recorded
  outcome** (#12160). A member whose worker had already ended -- for example
  on `batch_no_capacity` -- could still be reported `not_launched`, with its
  cancelled earlier attempt added back to `job_ids`, when the scheduler scanned
  before the result reached it. The member now keeps its own error and recovery
  IDs, and freezing an unfinished member no longer extends a job ID list its
  worker still holds.
