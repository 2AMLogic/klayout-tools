- **`klt sim`: a `models.pdk_expect.stamp_sha256` pin now matches a worker
  that reports a `store-version-sha256` stamp** (#12455). The pin is a bare
  digest, read from a known-good worker's `pdk.stamp_sha256`, but it was
  always compared as a `sources-sha256` stamp. On a worker whose PDK has no
  readable `SOURCES`, the pin therefore never matched, even with an identical
  digest: `pdk_stamp_comparison` was `not_comparable` (`scheme_differs`),
  `--require-pdk-match` failed every unit after the job had run, with a
  message that printed the same digest as observed and expected, and a gated
  deck `--resume` ran finished units again. The pin is now compared under
  whichever of the two schemes the worker reports. An equal digest for the
  requested variant is a `match`; a different digest is a `mismatch`
  (`pdk_stamp_mismatch` under the gate) on a store-version worker too, where
  it used to be `not_comparable`. A worker stamp under any other scheme is
  still `scheme_differs`, and without a pin a submitter stamp and a worker
  stamp under different schemes are still not comparable. The resume
  fingerprint of a pinned gated run is unchanged, so saved shard maps still
  attach.
