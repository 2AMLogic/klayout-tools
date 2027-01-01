- **`klt lvs`: a parallel resistor fold that had the layout deck's width offset applied once at the combined width is now disclosed as a `device.parallel_fold_offset_absorbed` warning** (#12413).
  Under `options.combine_devices` with a `layout.deck`, N identical parallel
  resistors of width `w` fold into one device of width `N·w`, and the
  post-combine correction applies the deck row's signed `width_offset_um` at
  that width instead of once per unit. The compared resistance therefore
  differs from the resistance of N separately modeled units, and nothing in
  the report said so: two 2 µm sg13g2 `rhigh` units of `L = 10 µm` compare at
  3474.343434 Ω where the units modeled separately give 3509.387755 Ω, and a
  20-unit group is 1.88 % low. The compare is unchanged (same compared values,
  `status`, exit code, `error_count` and `category_error_counts`); each such
  fold now adds one `severity: "warning"`, `side: "layout"` entry whose
  `details` carry `folded_primitives`, `unit_w_um`, `combined_w_um`,
  `width_offset_um`, `unit_r_ohm`, `layout_r_ohm` (the value compared) and
  `unit_model_r_ohm`, plus `unit_model_assumption` (the unit model takes each
  written unit `r` as body-only, which a default-extracted `layout.netlist` is
  not). Emitted for inline and pre-extracted layouts, once per folded group,
  and only for a fold the lineage verified as a pure parallel group of
  identical units; not emitted for a deck row without a width offset, with
  `options.apply_resistor_fixed_offset: false`, after a rolled-back combine,
  or under `options.combine_devices_per_circuit`.
  `device.series_fold_offset_absorbed` is unchanged and stays the series-chain
  entry.
  The fold lineage behind it now tells apart nets that share a name, as a
  labelled cell placed twice leaves in a flattened layout. Before, one such
  cell voided the lineage of its whole circuit, so `device.unmatched` and
  `device.property` findings there now also carry the `details.constituents` /
  `details.combined_parameters` they were missing.
