- **`klt lvs` matches ASAP7 folded-stack and series-order cells under
  `options.normalize_stacks`** (issue #8191): the 28 `KNOWN_UNSUPPORTED_ASAP7_CELLS`
  masters now match their CDL with `options.anchor_top_level_pins: true` when the
  opt-in, FinFET-only `options.normalize_stacks: true` is set. Before the comparer
  runs, every circuit pair the two netlists share is reduced to one canonical
  form -- series chains re-ordered by gate key through nodes that carry nothing
  but two same-class MOS source/drain terminals, parallel series stacks with the
  same gates folded (`NFIN` summed), and the device groups along a path of such
  series cuts sorted -- on the layout and the reference alike, per library cell
  and before any flatten. A pair whose two sides already draw their stacks the
  same way is left untouched, so the 181 masters that match today get no entry; a
  tap, gate, pin or subcircuit pin on a node takes it out of every reduction.
  Each applied reduction adds a `severity: "warning"` `topology.stack_normalised`
  entry to `mismatches[]` (`details`: `circuit`, `kind` of `series-order` or
  `parallel-fold`, `chains`, `devices_before`, `devices_after`, plus `stages` for
  series-order and `status` for parallel-fold), so a match reached this way is
  never indistinguishable from an identity match. The option is echoed as
  `options.normalize_stacks` (`false` when omitted), replayed by `--check
  --rerun`, and refused (exit 1) on a planar deck. A still-mismatching pinned cell
  keeps its `topology.known_limitation` warning, worded for the option's state.
  With the option off every verdict and entry is unchanged.
