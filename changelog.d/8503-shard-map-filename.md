- **`klt sim --attach` reports a shard map under the wrong basename with its
  own `error.code`** (issue #8503, 2026-12-01, an `error.code` change on a
  single failure path — `klt sim` `schema_version` unchanged, no field
  added or removed): `--attach` routes any `*.json` argument to the
  shard-map path, but both handlers (the corner grid's and the deck list's)
  refused the file unless its basename was literally `batch-shards.json`,
  and reported that as `error.code: "resume_fingerprint_mismatch"` — the
  code `sim.md` defines as a request-digest / fingerprint mismatch — with
  a message ("expected a job id or a batch-shards.json shard map") that
  read as if the caller had passed the wrong kind of input. The refusal
  fired before the file was opened, so a caller who archived maps per
  member as `<member>.batch-shards.json` hit it on every map and was sent
  to check the request digest instead of the filename. The constraint
  itself stays (the corner path re-opens the map as
  `<dir>/batch-shards.json`), but the refusal now carries `error.code:
  "batch_shard_manifest_filename"` and a message naming the required
  basename, the offending one and the fix (copy or rename it to
  `<dir>/batch-shards.json`, or pass a job id); `docs/cli/sim.md` and
  `docs/json-contract.md` document the requirement and the new code. The
  "unreadable" branch of the same handlers keeps
  `resume_fingerprint_mismatch`.
