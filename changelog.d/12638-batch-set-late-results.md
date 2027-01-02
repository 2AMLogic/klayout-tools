- **`klt sim --batch-set` keeps results collected after a launch timeout**
  (#12638). If a worker finishes while the set is still running, its report
  or error replaces `not_launched` in the envelope, manifest and text summary.
  The set still returns without waiting for that worker and shows the latest
  shard states if collection is unfinished.
  A late partial report keeps the IDs of jobs still on the fleet, and a job
  that may have started is no longer given cancel advice. A set also ends when
  the fleet refuses a closed member's job while other members wait for its slot.
