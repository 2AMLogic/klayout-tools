- **`klt sim` records the executing host's digest of a runner-resolved
  `.include`** (#10544). An include the executing host resolves for itself (a
  `$PDK_ROOT/<rel>` target, or a path under the forwarded `models.pdk_root`)
  was reported as `{target, sha256: null, unhashed_reason}` and nothing more,
  so a `batch` report could not say which bytes of that file were simulated.
  Each such entry now also carries `runner_sha256`: the SHA-256 the executing
  host computed over the file the target expanded to. On `batch` it is the
  runner's value, per job on `environment.remote.runner_netlist_closure[]`
  (each `fleet[]` member under sharding) and on the top-level
  `environment.netlist_closure[]` only when every job reported the same
  digest. The submitting host never supplies it. It is also `null` where a
  `$PDK_ROOT/<rel>` entry stands for a written path that the run's pinned
  root would expand to another file. `local` / `local-parallel`
  record this host's own digest, and SSH `remote` keeps `null`. `null` means
  unknown (an older runner, a lost or disagreeing shard, an unreadable file)
  and never changes a run's status or exit code. `sha256` stays `null`, so
  `klt sim --check`, resume keys and the staged-input comparison read the
  report as before. Netlist-body `.lib` targets are not covered. See
  `docs/cli/sim.md`, "`environment.netlist_closure`".
