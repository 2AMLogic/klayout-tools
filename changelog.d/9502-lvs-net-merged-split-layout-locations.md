- **`klt lvs` says where in the layout a `net.merged` / `net.split` is, and
  `--markers` writes those places as a KLayout report database** (#9502):
  a merge or a split was reported as structural net ids only -- and a
  `net.merged` entry names no layout net at all -- so finding the extra
  connection (or the break) meant re-reading the extracted devices and
  guessing at the geometry. On an inline-extraction run (`layout.file`,
  `klayout` engine) each such entry now carries `layout_locations`: one
  item per layout net the entry's own compare events tie it to, each
  `{"net", "cell", "layer", "datatype", "bbox_um"}` -- the net's first drawn
  conductor shape in top-cell coordinates, in micrometres (first interconnect
  layer in deck stack order the net has a shape on, then the lowest-sorting
  box), so the same layout always reports the same box. For a merge the
  items name the layout net that absorbed the leftover reference net; for a
  split the entry's own leftover fragment first, then the fragment the
  comparer still paired, so the open lies between the two boxes. The key is
  omitted, never `null`, when nothing was located -- every other category, a
  pre-extracted `layout.netlist` compare, the `netgen` and `klayout-runset`
  engines, a net drawn on no conductor layer -- so those reports are
  byte-identical to before: additive, **no `schema_version` bump**, and
  `status`, `mismatch_count` and every existing entry field are unchanged.
  `klt lvs --markers <path>` writes the same locations as a `.lyrdb` that
  opens on the layout (one item per located entry, in the report's top
  cell, a polygon and a net-name label per location); it is off by default,
  changes nothing in the report, is rejected with `--check`, and fails with
  the usual error envelope on an unwritable path. `--check --rerun` compares
  the field like any other, except against a committed report that carries
  it nowhere. Reproduces the filer's case: two marked sky130 resistors
  whose terminal nets a strap 10 um tall (against each 1 um body) merges
  where it reaches into the marked segment -- the `net.merged` entry's
  location falls inside the strap, and the cut-middle-node split reports
  both fragments. The locations are read from the extraction's own
  `LayoutToNetlist`, which `klt lvs` now keeps alive through the compare
  (`Net.cluster_id` survives the detached `dup()`); no net is located unless
  a merge or split was reported. Four helpers moved verbatim to hold the
  file-size ratchet (`_annotate_case_collision_merges` to the new
  `lvs_net_merge_split.py`, `_force_mismatch_on` to `lvs_base.py`,
  `_validate_portable_paths` to `lvs_run_options.py`, `_unread_stream_layers`
  to `extract_layer_coverage.py`). Docs: `docs/cli/lvs.md`'s
  `layout_locations` row and "`net.merged` / `net.split`: layout locations
  and `--markers`", `docs/json-contract.md`.
