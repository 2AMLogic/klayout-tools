- **`klt sim --resume` no longer splices corners from two ngspice builds
  into one report** (#10329). The local checkpoint's fingerprint covers the
  request, not the engine, so a sweep interrupted under one `ngspice` and
  resumed after an upgrade, a rebuild or a change of `options.ngspice_binary`
  / `$KLT_NGSPICE_BINARY` / `PATH` reused the first engine's corners while
  the report named the second. A local `ngspice` checkpoint now records its
  executable's resolved path, sha256 and `--version` banner, and `--resume`
  reuses a recorded corner only when all three match what resolves now.
  Otherwise every corner is re-run rather than refused: `resumed_corners`
  is `0` and stderr names both executables. A local checkpoint written
  before this change records none of the three and is re-run in full once.
  `xyce`, deck-list and off-host resumes are unchanged. The JSON report is
  unchanged.
