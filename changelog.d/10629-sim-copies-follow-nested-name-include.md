- **`klt sim`'s gated and `supply_waveforms` copies follow a nested `$NAME`
  include and load the netlist's own files** (#10629).
  ngspice expands a `$NAME` that starts an include target in any file. The
  per-instance mismatch gated copy (`monte_carlo.instances`), the per-corner
  `supply_waveforms` copy and the `--op-lint` deck's copy did not follow such
  a target below the netlist, so a relative include inside the file it named
  was resolved from the copy's directory: with `blk/f.cir` including
  `$MODELS/models.cir`, and `models.cir` including `corner.inc` that exists
  beside the netlist (1k) and beside itself (2k), the original read 1k and the
  copies read 2k without an error; a `$NAME` with a relative value made the
  copies fail to find the file at all. Each copy now follows the target with
  the environment the corner runs with, where `$PDK_ROOT` is
  `models.pdk_root`, and pins what the file includes to the file the netlist
  loads. The gate's PDK search check sees a PDK file named by `$PDK_ROOT`
  from below the netlist too, so one whose relative include resolves to a
  design file is refused before dispatch as a body-named one is. The stager's
  caps (64 files, 32 MiB) now bound only the files spliced into the gated
  copy, so a library a fragment names through `$NAME` of any size still runs
  locally. On `remote`/`batch` a gated copy no longer uploads a deck that
  takes a file chosen by a variable of the submitting host: an include of a
  spliced file that names a variable other than `$PDK_ROOT` is refused by
  file and line, as the netlist as written is. `--op-lint` also starts ngspice
  with the resolved install as `PDK_ROOT`, as a sweep corner does.
  `scale_supply_waveforms` moved from `sim.py` to `sim_supply_waveform.py`
  (the file-size ratchet) and takes the corner's `pdk_root`. Verified on
  ngspice-47: for the `variable`, `variable-quoted`, `variable-relative` and
  `variable-library` layouts, the gated copy and a rescaled `supply_waveforms`
  copy read `-1 mA` of `i(v1)`, the original's current, where they read
  `-0.5 mA` or nothing.
