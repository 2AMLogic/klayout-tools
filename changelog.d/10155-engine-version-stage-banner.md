- **`klt place-and-route` names its engine from the stage banner before
  probing `openroad -version`** (#10155). `engine_version` is read from the
  `OpenROAD <version>` splash every stage's retained log opens with -- live
  or `--resume`d alike -- so a container wrapper whose one-shot probe
  exceeds its 5 s budget on a loaded host no longer leaves a completed
  route silently `null`. Every stage log is read: when they name more than
  one build (a `--resume` across an engine upgrade), `engine_version` is
  `null` and an `engine version mixed:` warning names each build and its
  stage scripts, rather than one build standing in for the run. Only a
  newline-terminated opening line that is exactly the banner with a real
  build string (`26Q3-2056-g41a28926b9`, `v2.0-17598-ga008522d8`, `26Q3`)
  counts; a word, a path, a cut-off or undecodable token names nothing. The
  probe runs only when no stage log carries the banner. A report left
  unresolved says so in `warnings[]` (and on stderr) while `status` and the
  exit code are unchanged. A local `pdk.rebuild_corners` aggregate takes
  the units' common build instead of probing again, is `null` with a
  warning naming each corner's build when they differ, and carries
  `warnings` only when unresolved.
