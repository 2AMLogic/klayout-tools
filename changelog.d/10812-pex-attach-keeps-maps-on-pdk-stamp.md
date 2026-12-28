- **`klt pex --attach` keeps the sharded legs' `batch-shards.json` when a
  required PDK revision check withholds the collected results** (#10812).
  Under `options.require_pdk_match`, an attach whose worker stamp the host
  could not match replaced every corner with an error carrying
  `pdk_stamp_mismatch` or `pdk_stamp_not_comparable` and then deleted every
  leg's `batch-shards.json`, although the shard jobs had run and been
  collected, so the paid-for results could no longer be addressed. A leg with
  such a corner now counts as not collected: every map is kept (all or
  nothing, as for a lost shard, #10804) and a repeated `--attach` that reads
  a matching stamp collects every leg without submitting anything. A clean
  attach, or one whose corners carry only ordinary simulation errors, still
  removes the maps. The shard map's fingerprint includes the run's PDK
  requirement (the `models.pdk_expect` pin, else the submitting host's own
  stamp), so a repeated `--attach` refuses the map
  (`resume_fingerprint_mismatch`) once that changed; the kept maps still
  record the shard job ids for a per-job `klt sim --attach`. See
  `docs/cli/pex.md`, "Recovery" under `--hosts`, `--resume`.
