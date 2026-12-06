- **`klt pex` errored `delta[]` rows reference their leg's remote jobs instead
  of embedding the whole job record** (issue #9142, narrowing — `klt pex`
  `schema_version` unchanged at `2`): `delta[].error.remote` used to be a
  verbatim copy of the blamed side's `environment.remote`, so a sharded batch
  leg repeated every shard's job record and `worker_environment` on each of
  its errored rows (one 45-corner run carried 180 byte-identical 14.5 KB
  blocks, 2.68 MB of a 4.77 MB envelope). It is now `{"job_id": "<id>"}` for a
  single job or `{"job_ids": [...]}` for a sharded leg — one slot per
  `fleet[]` shard in fleet order, `null` where a shard was lost or reports no
  usable job id — and the key is omitted when the side names no usable job id
  (a local run, an empty or all-lost fleet, an instance-only record). The
  complete record was never row-only: it stays once per leg at
  `testbenches[].sides.<side>.environment.remote`. A consumer that read other
  keys off `error.remote` must read them from that side record. As a
  consequence `klt env-provenance lint-envelope` no longer reports the
  duplicated `worker_environment` image paths once per errored row. See
  `docs/cli/pex.md` and `docs/json-contract.md`.
