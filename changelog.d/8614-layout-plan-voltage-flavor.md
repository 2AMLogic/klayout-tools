- **`klt layout-plan execute` derives `voltage_flavor` for sky130 MOS groups
  from the netlist's device models** (#8614, additive — `schema_version`
  unchanged): a `mos_array`/`diff_pair` group whose `params` omit
  `voltage_flavor` now draws `hvi` for `sky130_fd_pr__*_g5v0d10v5`, `lvt` for
  `*_01v8_lvt` and `nvt` for `*_05v0_nvt`, recorded in `resolved_params` with a
  `warnings[]` entry. Before, a `form: "subckt-call"` netlist of 5 V devices
  without hand-written `voltage_flavor` produced a 1.8 V layout with exit 0
  and a default `klt lvs` `match` (only `compare_mos_flavour` caught it). An
  explicit `voltage_flavor` still wins; one that contradicts the model, or a
  group mixing models that need different markers, now warns. Layouts that
  relied on the missing marker now gain `hvi` (75/20) geometry. Other PDK
  families and the read-only `hvt` model are unchanged.
