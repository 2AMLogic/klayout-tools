- **`klt sim --resume` reruns local corners when the ngspice path,
  executable hash or version banner changes** (#10329). Previously, resuming
  after an upgrade, rebuild or path change could reuse the first engine's
  corners while the report named the second. A local `ngspice` checkpoint now
  records its executable's resolved path, sha256 and `--version` banner.
  `--resume` reuses a recorded corner only when all three are available and match.
  Otherwise every corner is re-run rather than refused: `resumed_corners`
  is `0` and stderr names both executables. A local checkpoint written
  before this change records none of the three and is re-run in full once.
  `xyce`, deck-list and off-host resumes are unchanged. The JSON report is
  unchanged.
