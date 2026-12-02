- **`klt layout-plan execute` writes only the block's interface as GDS labels, in the
  netlist's own spelling, and `pins[].labelled` follows the stream** (#8617, 2026-12-02).
  The top cell now carries one text per subcircuit port, spelled as the `.subckt`
  header spells it (`flag_in`, not `FLAG_IN`), and no text for routed internal nets
  (`RC`, `RCB`), so `klt lvs` of the written GDS reports equal layout and reference
  pin counts instead of the internal nets as `layout_only_pins`. JSON net identifiers,
  `routing.nets` keys and connectivity stay the canonical upper-case digest names;
  a netlist with no ports, or a digest from before the spelling field, labels as
  before. `pins[].labelled` is now `false` for a port whose route drew no label
  (it used to read `true` while the stream held no text), in `klt gen-compose` too.
  The netlist digest gains an optional `nets[].port_name`.
