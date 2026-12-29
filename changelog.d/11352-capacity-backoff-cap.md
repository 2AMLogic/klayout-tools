- **`request.batch.capacity_backoff_cap_s` caps how long a `klt sim`
  capacity wait may sleep between re-launches** (issue #11352; one opt-in
  request field, default unset -- no flag, no environment variable, no
  `schema_version` bump and no change to refusal codes or `capacity_wait`
  report fields). The capacity wait (`--wait-for-capacity` /
  `batch.capacity_wait_s`) retried a refused launch on a backoff that doubles
  from 30 s to 10 min, so a long wait slept through brief openings in the
  shared vCPU budget while a later submission, asking sooner, was launched
  first. The headroom watch (issue #11399) covers that only while the fleet
  reports `vcpu_headroom` and the refusal names its hold; a fleet that sets no
  budget, a failing status command or a refusal without the figures leaves
  the wait on the timer. The new field lowers the ceiling the backoff doubles
  up to, from 30 s (the schedule's own first retry) to 600 s (the default),
  while the budget still decides how long the wait lasts. With `60` the
  re-launches come after about 30 s, then 60 s at a time. The first
  re-launch, the jitter, the clipping of the last sleep to the budget, the
  refusal code of an exhausted wait, the single attempt at a zero budget,
  the immediate exit on an unrelated failure and the three re-launches of an
  unconfirmed reservation are unchanged, and a fitting headroom reading
  still ends a backoff early. Every re-launch is a paid `launch --apply`
  holding a counted reservation while the fleet decides (issue #11274), so a
  low cap asks the fleet more often on behalf of other clients; a value
  outside `[30, 600]`, a `bool` or a non-number is refused before any S3
  write, and the dry run refuses it the same way. The field is
  part of `request_sha256`, so keep it unchanged between a submit and its
  `--attach` or `--resume`; a shard map submitted with only
  `--wait-for-capacity` now also attaches with a request file that has no
  `batch` block. See `docs/cli/sim.md`,
  "Capacity refusal and `batch_no_capacity`".
