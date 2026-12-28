- **`klt lvs`: `layout.abstract_cell_pins` declares the pin texts a stripped abstracted cell is missing** (#9145, 2026-12-06).
  A GDS-start request with `layout.abstract_cells` names each missing pin as
  `{cell: {pin: [[layer, datatype, x, y], ...]}}`: the access point in
  cell-local database units, on the deck's poly or metal label layer. Inline
  extraction draws the texts into the loaded layout before pins resolve and
  terminal poly is collected, so the committed GDS is compared unmodified and
  the report's layout digest is the file's own. A declared pin then resolves
  like an in-cell label, including several access points per pin and the LEF
  merge. A cell the globs did not select, a layer the deck reads no pin from,
  a malformed entry, or one point naming two pins is an application error
  naming the cell or entry. The declaration is echoed as
  `abstract_cell_pins` and replayed by `--check --rerun`. It is inline
  extraction only: refused beside `layout.netlist`, without
  `abstract_cells`, and by the `klayout-runset` engine.
