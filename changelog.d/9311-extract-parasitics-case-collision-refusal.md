- **`klt extract --parasitics` no longer writes a netlist in which two distinct nets of one circuit differ only by case** (#9311).
  The `--parasitics` refusal (#7091) compared the layout's own net names, so it missed
  every collision the writer creates later: the writer's `$<n>` suffix for a repeated
  label (two `Y` nets beside a drawn `y$1` were written as `Y$1` and `y$1`, one node to
  ngspice and a short between the PMOS drain and the NMOS source), a port added by
  `--tie-declared-pins`, and the nodes the parasitic model adds — and it refused names
  the writer spells apart (`ß` beside `SS`). A persistent parasitic deck is now
  screened like a device-only one (#9279), on the spelling each node has in the
  finished deck, before the output is opened: the duplicate-suffix and tied-port
  fixtures exit 1 naming `Y$1` / `y$1` and `B` / `b`, a fresh destination is left
  absent and an existing one untouched, and a `ß` / `SS` layout writes. The layout-name
  check is kept, ASCII-folded, for the one risk the node spellings do not show: the
  merged `A,B` (written `A|B`) beside a literal `a|b` (written `a\x7cb`) still names its
  parasitic cards `RA_B_t0` / `Ra_b_t0`, duplicate devices to ngspice, so that deck is
  still refused. `--no-netlist` still returns the report with its warning.
