- **`klt lvs --engine klayout-runset` can assert a drawn well/substrate tie**
  (#11557). A schematic that ties every body terminal to its rail (HBT `S`,
  MOS `B`, a poly resistor's or an inductor's substrate on `vss`/`vdd`, no
  tap instances) now matches a layout drawing the PDK's tap cells between
  the rail and the body net. `hints.layout_short_nets: {"nets": [[...]]}`
  states the tie: each group is `[rail, body_net, ...]`, and immediately
  before the foundry compare klt removes the tap devices (two-terminal
  resistor-class devices such as IHP's `ptap1`/`ntap1`) bridging the rail
  and each body net of the extracted layout netlist and joins the body net
  into the rail. The foundry runset runs unmodified behind the same
  include-and-extend wrapper as the abstract-cell name-binding overlay, so
  the verdict is still its own compare; the report keeps binding the
  schematic flow's own file (`reference`, `environment.reference_sha256`)
  and `provenance.runset.comparison_mode` reads `foundry_runset_plus_overlay`.

  Each applied tie is one `hints.layout_short_nets_applied` warning naming
  the circuit, the nets and the tap classes removed; the groups are echoed
  as the report's top-level `hints` and replayed by `--check --rerun`. A
  name resolving in no circuit of the extracted layout netlist, a pair no
  tap device bridges (so nothing arbitrary can be joined and no real open
  hidden), and a name carried by two nets of a circuit are application
  errors (exit 1); a tap no asserted pair covers still reads `mismatch`.
  Requests without the field are unchanged.
