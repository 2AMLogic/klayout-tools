- **`klt lvs`: a `device.unmatched` / `device.property` finding produced under `options.combine_devices` names the devices its fold absorbed** (#9208, 2026-12-07, additive — `klt lvs` `schema_version` unchanged).
  The `device.layout` / `device.reference` id of such a finding is the
  **post-combine** survivor, whose name is one of the folded devices' own
  names only by coincidence: a committed report could list `\$5` (`w_um`
  10.0) against a 5 µm reference while `\$5` was a different, 5 µm device in
  `klt extract`'s netlist and in the netlist `options.keep_extracted`
  retained, and nothing said which drawn devices the fold had merged. An
  entry that names a folded device now carries `details.constituents`
  (`{"layout": [{"circuit", "class", "device"}, ...], "reference": [...]}`,
  the survivor first and then the absorbed devices sorted by name, each named
  as in the netlist the combine started from, in KLayout's own spelling; a
  side that did not fold is its own one-member list where its circuit's
  replay was verified, and has no entry otherwise) and
  `details.combined_parameters` (each side's class parameters as compared,
  spelled and in the units of `property.name`). Membership is established by
  replaying the fold on a pre-combine snapshot and keeping it only where the
  replay reproduces KLayout's own result, so a fold is reported only when it
  is known. Categories, counts, severities, the verdict and entries that
  name no fold are unchanged. `--check --rerun` compares both keys, and a
  report committed before they existed still replays. See
  `docs/cli/lvs.md`, "`details.constituents` / `details.combined_parameters`".
