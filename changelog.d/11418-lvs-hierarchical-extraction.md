- **`klt lvs` can keep the layout hierarchy through inline sky130 extraction** —
  the opt-in `layout.hierarchical: true` extracts each cell definition once and
  flattens afterwards, so the compare sees the circuit the flat path produces.
  Inputs it does not model are refused by name (#11418).
