- **`klt sim --adopt-legacy-fingerprint` recovers a pre-#8390 Monte Carlo
  shard map** (#11555). #8390 keyed the drawn seeds into the resume
  fingerprint, so a sharded batch Monte Carlo campaign collected by an older
  client could be neither resumed nor attached on a current one: `--resume`,
  a `--batch-set` member and `--attach <batch-shards.json>` all refused with
  `resume_fingerprint_mismatch`, the refusal a genuinely changed request
  gets, and the only recoveries re-billed every finished draw. With
  `--resume --adopt-legacy-fingerprint` (also a `--batch-set` member) the map
  and checkpoint are now adopted when the retained evidence shows they belong
  to the request: the stored fingerprint must be the request's hash as a
  client before #8390 computed it, the map's `request_sha256` must name the
  request (a `--submit-only` map records one; a blocking run's does not, and
  is refused by name), and the deck must include nothing, since that scheme
  keyed no `.include` closure. Only a request that draws Monte Carlo seeds is
  recognised. Each collected corner, found by its `corner_id`, must carry the
  seeds the request draws for its unit; one that does not (or that the client
  synthesized, a PDK-gate refusal included) is set aside to run again in a new
  job. Nothing is rewritten unless `--resume` could reuse the state.
  Checkpointed units are taken only from a `checkpoint.json` that records the
  request's digest (a pre-#8390 client wrote none); otherwise they are
  collected again from their shard jobs. The map and checkpoint are rewritten
  under the current fingerprint, so the next `--resume` needs no flag. `--attach <batch-shards.json>
  --collect-partial --adopt-legacy-fingerprint` reports the finished shards
  and writes nothing. Both record what they verified under
  `environment.remote.legacy_fingerprint` (`stored_fingerprint`,
  `current_fingerprint`, `verified_units`, `unverified_units`). Every new
  shard map and checkpoint records its `fingerprint_scheme`, and a hash
  mismatch now says whether the map's scheme differs from the client's, is
  unrecorded, or is the client's own with a fingerprinted input changed.
  Default behavior without the flag is unchanged, as is the #10900 attach
  tolerance. The guide documents the opt-in, its evidence and the
  #8390/#8395/#11270 migration boundaries.
