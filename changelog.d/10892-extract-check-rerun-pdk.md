- `klt extract --check --rerun` replays the PDK a committed report records
  (#10892). A report produced with `--pdk` used to verify as `drifted` (exit
  3) even when nothing had changed: the rerun resolved no PDK, so `pdk`,
  `provenance.pdk` and `missing_flavour_markers` read empty on the fresh
  side, and a `--pdk`/`--pdk-root` given beside `--check` was dropped. The
  rerun now honours those flags first, then the recorded variant, and replays
  `--device-model` with it.
