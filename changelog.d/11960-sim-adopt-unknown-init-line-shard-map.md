- **A batch shard map from before init lines were fingerprinted can be resumed
  again** (#11960). A blocking run's `batch-shards.json` written before #11270
  was refused on `--resume`, even for a request that declares no
  `options.ngspice_init`, and the message said to delete it. The refusal now
  keeps the map, and `--resume --adopt-legacy-fingerprint` adopts it on your
  assertion that its jobs ran without declared lines. Old jobs' worker evidence
  is checked, contradicted units run again, and the report records the result in
  `environment.remote.unkeyed_ngspice_init`.
