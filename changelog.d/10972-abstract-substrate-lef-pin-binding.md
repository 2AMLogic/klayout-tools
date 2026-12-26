- **`klt extract --abstract-cells` binds every substrate-layer LEF pin to the deck's substrate global without probing, whatever the cell draws** (#10972, no JSON field added or renamed, `schema_version` unchanged).
  A `--abstract-cell-lef` `PIN` whose every `PORT` box is on a substrate layer
  (`pwell`/`psub`/`subs`: sky130 `VNB`) is the cell's substrate body. The
  no-probe binding of #4571 applied it only to a cell that draws an untapped
  NMOS body and no tie of its own. On any other cell the pin was still probed
  and landed on whatever conductor crossed the box centre inside the cell: a
  fill or spacer cell's own `VGND` rail, an antenna diode's own `DIODE` pad.
  One pin name then reached several nets, and `klt lvs` `power_connectivity`
  reported `power.inconsistent_pin_net` on it for a correctly routed block.
  The binding now also covers a cell with a substrate tie of its own, a cell
  with no device, and a cell whose pins all come from the LEF
  (`resolution_source` `lef_abstract`, including LEF-only hard macros).
  **Behaviour change:** such a pin used to reach a rail or a signal net and
  now reaches `vsubs`, the same as a logic cell's. A label of the cell's own
  that names the pin still wins over the LEF, and a pin that also declares a
  routing box is still probed. `abstracted_cells[].pin_count` and every other
  pin's connection are unchanged. The `bound ... substrate-role pin(s)`
  warning (#5632) counts the newly bound instances, so it can now fire for a
  layout where it did not before; the binding cannot tell a tied substrate
  from an untied one, and `vsubs` is still an isolated node unless something
  ties it. See `docs/cli/extract.md`, "Substrate-layer LEF pins".
