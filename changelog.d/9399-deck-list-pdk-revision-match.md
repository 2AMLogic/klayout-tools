- **`klt sim` enforces a PDK revision match on batch deck-list requests**
  (#9399): `--require-pdk-match` / `options.require_pdk_match` is accepted for
  `decks[]` on `batch`, with the corner request's semantics (#3462). The
  collected report keeps the worker's stamp in
  `environment.remote.worker_environment.pdk`; a mismatch marks the job's units
  `error` with `pdk_stamp_mismatch`, unusable evidence with
  `pdk_stamp_not_comparable`, and a matching stamp preserves each unit's own
  verdict. A split run grades each shard against its own worker and keeps
  `worker_pdk` and `pdk_stamp_comparison` on every `environment.remote.shards[]`
  entry. `--submit-only` grades at collection, so repeat the flag at `--attach`
  (or pin `models.pdk_expect.stamp_sha256` in the request); `--resume` is
  refused with the gate.
