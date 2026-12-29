- **`klt sim` says when its ngspice digest is a launcher script's, and
  reports the simulator behind it** (#11664). `environment.engine_build.binary_sha256`
  is the digest of the file the resolved `ngspice` path names, and on hosts
  where that entry is a small `#!` script that `exec`s the simulator from a
  versioned directory it identified the script, not the build, and stayed put
  across rebuilds of the binary behind it. `engine_build.binary_kind` now says
  which the file is (`"binary"`, `"launcher"`, or `null` when unreadable), and
  for a launcher `launcher_target` and `launcher_target_sha256` name the file
  its `exec` chain ends at -- followed through any further launcher -- and
  hash it, so a rebuilt target with an unchanged launcher reports a new
  digest. The target is read only with certainty: an `exec` naming a variable,
  a `PATH` lookup or a relative path, a conditional, redirection, pipeline,
  second `exec` or sourced file, a shell given `errexit`/`nounset`/`noexec`,
  `env` options that consume or split the next word (`-C`, `-S`), a non-POSIX
  interpreter, or a chain over 8 hops leaves both `null`, the run is no
  different, and the script's own digest is never compared as the build's. The
  batch worker capture reports the same three keys (a runner image predating
  this leaves them `null`), a split run reports them only when every member
  agrees, and `engine_build_comparison.digest` now compares the simulator's
  digest on each side -- a launcher's target, not its script -- or nothing
  when either side is unknown, so the same build no longer reads `mismatch`
  between a client launcher and a worker binary; the submitter's
  `client_engine_build.launcher_target` is `null` on off-host reports (a
  client path) and a `--portable-paths` report keeps a local launcher target's
  basename alone. A local `--resume` records the chain too and reruns every
  corner when a readable launcher's target, or any launcher along the chain,
  changes; a wrapper klt cannot read still hides a replacement with an
  identical banner. A directly executed binary, symlink included, reports the
  same `binary_sha256` as before. `klt pdk --load-probe`'s
  `load_probe.engine_build` carries the same keys. Additive: no
  `schema_version` bump.
