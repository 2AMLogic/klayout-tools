- **`post_route_spef` on the ASAP7 FinFET deck keeps a routed net that reaches only an abstract-only hard macro** (#10321).
  Since #10309 the pass extracts flat, because `klt extract --deck asap7` refuses every
  abstraction. A hard macro placed from an abstract LEF view reaches the merged GDS as pin
  metal with no device layers, so searched flat it contributes no device, and KLayout's
  netlist purge takes a device-free cell together with every net wired only to its pins. A
  routed DEF net whose only instance connections were that macro's pins — `( PIN in_a )
  ( u_macro A )` — therefore left the SPEF with no error and no warning, and `spef_sta`
  timed it with no parasitics. The pass's extraction names nets from the DEF
  (`--def-net-names`), and that run now keeps such a net: its `*D_NET` block, its port
  and the DEF-derived `*CONN` entry for the macro pin are in the SPEF, carrying the routed
  wire's own capacitance. The same `klt extract --deck asap7` without `--def-net-names`
  still purges the net, and planar extraction and `klt lvs` are unchanged.
  `docs/cli/place-and-route.md` states what a FinFET SPEF carries for such a net under
  "Hard macros are abstracted".
