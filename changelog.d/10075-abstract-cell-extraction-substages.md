- **`klt extract --abstract-cells` and `klt lvs` report the extraction's
  sub-stages and the wiring count** (#10075; additive — **no**
  `schema_version` bump). A 470k-instance flat block spent 91 minutes inside
  `device_extraction` with only the generic heartbeat to show for it: the
  wiring loop probes and binds each matched instance's pins one at a time,
  and nothing said so. The planar stage now opens `region_preparation` before
  the native call, `netlist_postprocess` after it, and `abstract_cell_wiring`
  inside that whenever cells were abstracted. The wiring stage's heartbeat and
  narrated `finished` line end with `-- done/total instances` -- one monotonic
  count across every matched cell type, each repeated placement counted,
  printed on the heartbeat and the `finished` line only, never once per
  instance, so the final `total/total` shows even when the wiring ended before
  the first heartbeat. In the default heartbeat-only mode the count rides the
  heartbeat and a run that ends first stays quiet; `--no-progress` writes
  nothing and stdout is never touched. `timing.stages` gains
  `region_preparation` and `netlist_postprocess` on every planar run and
  `abstract_cell_wiring` under `--abstract-cells`; the planar
  `device_extraction` value is now the remainder outside them (the
  `finished in Ns` line is still the inclusive wall time) and
  `sum(stages) + unattributed_seconds ≈ total_seconds` still holds. `klt lvs`
  narrates the same lines under its `extract_layout` stage; the FinFET
  (`asap7`) extractor and the `l2n_extract_netlist` GIL note are unchanged.
  See [`docs/cli/extract.md`](docs/cli/extract.md) "Progress and timing".
