- **`klt sim --attach <shard map>` keeps the request identity a collected
  shard map recorded, so a re-attach of a differing request is refused**
  (#9983). `batch-shards.json` records `request_sha256` and
  `request_sections` at `--submit-only`, and `--attach` refuses a request
  that digests differently, naming the field. The rewrite an `--attach` (or
  `--collect-partial`, or a resumed run) made as it collected shards dropped
  both fields, so a second `--attach` on the same map with a request that
  differed in a digest-covered field (for example `--max-units-per-job 4`
  after `2`) was accepted with exit `0` and no diagnostic, assembling a
  report from shards submitted from another request. The rewrite now carries
  the recorded identity forward verbatim, a legacy whole-request digest
  included. A map that records none (a blocking run's) still records none:
  nothing is inferred from the attaching request. A `--submit-only` re-run
  still records the request it submitted. The map's schema is unchanged;
  these are the fields a `--submit-only` already writes.
