- **A batch `klt sim` deck-list report names the ngspice binary its worker
  ran** (#11629). A `decks[]` report collected from the `batch` backend now
  carries the same executable evidence a corner report does, so a harness that
  ships its own decks can tell "same deck, different engine build" from
  "different deck" without re-expressing the campaign as corners. The job's
  worker capture hashes the executable it selected -- the supplied deck bytes
  are untouched -- and the collected report exposes the lowercase SHA-256 at
  `environment.remote.worker_environment.simulator.binary_sha256` and at
  `environment.engine_build.binary_sha256`, beside the worker's banner
  (`version_banner`, with `probe`/`reason`). A blocking run and `--attach`
  read the same digest from the same artifacts. On a split run each shard keeps
  its own under `remote.shards[].remote.worker_environment.simulator`, and the
  run-level `environment.engine_build` reports a banner or digest only when
  every shard reports the same one (`probe: "disagreement"` otherwise;
  `binary_sha256: null` beside an agreed banner when one shard captured no
  hash). A missing or legacy capture, an unresolved executable, a failed hash
  or a malformed digest leaves the digest `null` and never fails the job or
  substitutes the submitter's hash; the deck path probes no submitter binary,
  so there is no `client_engine_build` or `engine_build_comparison` on a
  deck-list report, and a `local`/`local-parallel` deck report is unchanged.
  Xyce captures still omit the digest.
