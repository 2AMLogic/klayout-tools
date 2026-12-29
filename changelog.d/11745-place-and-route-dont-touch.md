- **`klt place-and-route` accepts `dont_touch`** (#11745),
  `{"instances": [...], "nets": [...]}` of exact names in the linked netlist
  that the resizer and clock-tree synthesis must leave as they are -- a delay
  chain, say, that timing repair would otherwise resize or remove without any
  equivalence check noticing. A name the linked design does not have fails the
  `floorplan` stage with one error naming every unresolved entry (OpenROAD's
  own `set_dont_touch` only warns). Protection starts immediately after
  linking and is carried into `place`, `cts` and `route` by the stage
  checkpoints. The lists are echoed as `applied.dont_touch`. Tap-cell cleanup
  fails if it would delete a protected instance, and global supply wiring
  fails if it targets a protected net. A later step that
  would have to change a protected object fails: `RSZ-3006` on a high-fanout
  net, `ODB-0370`/`ODB-0372` where `cts` builds a tree (so a protected
  flip-flop cannot go through clock-tree synthesis with other registers), and
  `ODB-0373` when antenna repair needs a diode on a protected net. `--eco`
  refuses the field. Without it, stage scripts and responses are unchanged.
  Additive: no `schema_version` bump.
