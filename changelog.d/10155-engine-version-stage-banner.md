- **`klt place-and-route` names its engine from the stage banner before
  probing `openroad -version`** (#10155). `engine_version` is read from the
  `OpenROAD <version>` splash every stage's retained log opens with -- live
  or `--resume`d alike -- so a container wrapper whose one-shot probe
  exceeds its 5 s budget on a loaded host no longer leaves a completed
  route silently `null`. The probe runs only when no stage log carries the
  banner, and only the engine's own opening line counts. A report left
  unresolved keeps `engine_version: null` and says so in `warnings[]` (and
  on stderr) while `status` and the exit code are unchanged. A local
  `pdk.rebuild_corners` aggregate takes its first `ok` unit's resolved
  version instead of probing again, and carries `warnings` only when that
  leaves it unresolved.
