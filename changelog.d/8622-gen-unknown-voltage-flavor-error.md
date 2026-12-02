- **`klt gen` rejects unknown `voltage_flavor` names on families with flavour tables** (#8622).
  `mos_array`, `diff_pair`, `guard_ring`, and `esd_device` now raise `GenError`
  (exit 1, JSON error envelope) when `params.voltage_flavor` is non-empty and
  not in `_PDK_VOLTAGE_FLAVOR_LAYERS[family]`, naming the bad value, the
  resolved PDK family, and its sorted accepted names (e.g. `hvi, lvt, native,
  nvt` on `sky130`). The `drc_hints.notes` "no marker layer resolved" entry is
  reserved for a PDK family with no voltage-flavour table at all.
