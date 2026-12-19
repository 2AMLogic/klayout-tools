- **`klt sim --resume` on `batch` no longer blocks the client after its job
  is done** (#9507, 2026-12-08). `checkpoint.json` was rewritten after every
  collected unit, so a campaign of N units serialised about N^2/2
  unit-records: a 9,000-unit job the fleet finished in minutes then took
  about 50 minutes to checkpoint, at roughly 3 units a second, and a
  45,000-unit sharded one hours. The collected set is now written once per
  set -- once after dispatch, and once per `--resume` harvest of a retained
  shard map -- so the cost is linear in the unit count. The file's format and
  fingerprint are unchanged and an existing checkpoint resumes as before; the
  `local` and `local-parallel` backends still checkpoint after every corner.
