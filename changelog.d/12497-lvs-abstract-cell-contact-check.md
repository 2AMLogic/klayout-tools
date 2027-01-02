- **`klt lvs`: `layout.abstract_cell_contact_check` warns where parent routing touches an abstracted cell's internal metal** (#12497, 2027-01-01).
  With `layout.abstract_cells`, a parent wire could short two internal nodes
  of one placed cell, or an internal node to a pin net, and the report was
  `match` with no warning: every pin kept its connection, and a separate
  compare of the cell never saw the parent's shape. Setting the new boolean
  beside `abstract_cells` makes inline extraction check each placement before
  it erases the cell. The report's `warnings` gets one entry per affected
  cell type, naming each affected placement (instance name, orientation,
  origin) and each contact (parent layer, internal layers, location in
  top-cell micrometres). Internal metal is the contact, metal and via shapes
  the cell's own wiring connects to none of its pins, so access to a pin
  through the cell's local wiring and a crossing with no via are not
  reported. As in flat extraction, a tap joins the pads in its well, and a
  resistor body, an inductor winding or a MiM dielectric separates them. The warning is informational: `status`, `mismatches[]` and the
  error count are unchanged. The check is off by default, is echoed as
  `abstract_cell_contact_check` and replayed by `--check --rerun`. It is
  inline extraction only: refused beside `layout.netlist`, without
  `abstract_cells`, and by the `klayout-runset` engine. It does not examine
  parent poly or diffusion, or contact between two abstracted placements.
  With `options.keep_extracted`, inline LVS reads a temporary copy of the
  layout so the checkpoint records the exact bytes extracted. If the input
  content differs at publication, LVS fails and keeps the previous checkpoint.
