- **`klt sim --dry-run` of a deck list on `backend: "batch"` reports
  `request_sha256`** (#12423, additive -- no existing field changes).
  `--find-completed` does not search for a `decks` request, and a caller
  holding a job id from elsewhere had nothing local to compare with the
  `request_sha256` that `--job-status` reports for it. A `valid` report now
  carries the digest a job submitted from that request file is staged with, in
  the `--report-out` document too, and `--format text` prints it on a
  `request_sha256: <hex>` line, as `--job-status` does. The dry run still takes
  no job id and asks nothing of the fleet. The value is the request file as
  loaded, so submission flags (`--max-workers`, `--max-units-per-job`) do not
  change it and every shard of a split submit carries it; it is not the digest
  in a `--submit-only` payload, which hashes the request as dispatched. It
  covers the request document only: a deck or include edited in place changes
  its `staged_files[].sha256`, not this digest. A deck-list dry run on another
  backend and a corner dry run are unchanged, and `--find-completed` still
  refuses `decks` requests. See "Checking a deck-list request against a known
  job" in `docs/cli/sim.md`.
