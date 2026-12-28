- **`klt lvs`: net rows name their owning circuit and, on an inline layout, where the net is drawn** (#9810).
  Each `mismatches[].net` and `net_correspondence[]` row of the `klayout` engine
  gains four optional keys: `layout_circuit` and `reference_circuit` (the circuit
  each side's net belongs to) and `layout_anchor`, one conductor bounding box
  `{cell, layer, datatype, bbox_um}` of that very net in top-cell coordinates
  (the `layout_locations` payload). Same-named nets that share a name, a
  `layout_id` and a circuit, such as the `y` output of each of N identical
  inverters, now get different anchors. `layout_anchor` is `null` for a net with
  no conductor shape and for every row of a pre-extracted `layout.netlist`;
  `reference_anchor` is always `null`. The keys are omitted from `klayout-runset`
  and `netgen` output, `schema_version` is unchanged, and `--check --rerun` still
  replays a report that lacks them. Each layout net is looked up once, shared
  with the `net.merged`/`net.split` locations.
