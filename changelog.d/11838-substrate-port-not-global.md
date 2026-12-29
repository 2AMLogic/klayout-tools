- **A `vsubs` port connection is no longer silently ignored** (#11838).
  `klt extract --parasitics` (and so `klt pex`) wrote `.GLOBAL vsubs` even
  when `vsubs` was also a port of the extracted `.SUBCKT`; ngspice resolves a
  global name ahead of a formal port, so the instance line had no effect and
  the substrate floated. The `.GLOBAL` card is now written only for substrate
  nets that are not ports, including in `--subcircuit` slices and combined
  multi-`--top` netlists. Where a name is global in one place and a port in
  another (another top, or a child or abstract-cell stub pin), that port is
  written `<name>__port`, which leaves every connection as it was. **Simulation results of a testbench
  that connects such a port now follow that connection.**
  `parasitics.substrate_dc_tie.nets[]` gains `scope` (`"port"` or
  `"global"`), and `node_scope` is no longer always `"global"`: it is
  `"port"`, `"global"` or `"mixed"`. A combined multi-`--top` report adds
  `deck_node` to an entry whose port was renamed.
