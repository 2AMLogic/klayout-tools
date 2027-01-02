- **`klt sim --batch-set` keeps results collected after a launch timeout**
  (#12638). If a worker finishes while the set is still running, its report
  or error replaces `not_launched` in the envelope, manifest and text summary.
  The set still returns without waiting for that worker and shows the latest
  shard states if collection is unfinished.
  A late partial report also names the current jobs it could not collect, even
  one that finishes later. Replaced attempts appear only in shard history when
  a retry raises an error.
  If a job may have started, every `not_launched` entry naming it recommends
  only a status check. Once no live member remains, the queue's grace
  window also bounds the wait for a refused or unconfirmed launch.
  A timed-out paid launch no longer escapes the launch budget while the client
  checks the fleet. With `--wait-for-capacity`, an unconfirmed launch keeps its
  job ID and its slot, so no other request launches in its place.
