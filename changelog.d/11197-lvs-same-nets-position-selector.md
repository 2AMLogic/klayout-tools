- **`klt lvs` `hints.same_nets` can select one of several same-named layout
  nets by label position** (#11197). A block placed N times gives N layout
  nets named e.g. `D[0]`, and a string hint bound only the first. Under
  inline `layout.file` extraction the layout side of an entry may now be
  `{"net": "D[0]", "at_um": [x, y]}`; `same_nets_applied` records it as
  written and `--check --rerun` replays it. A selector that matches no net or
  several, or that is used with `layout.netlist`, is an application error.
  String entries behave as before. See `docs/cli/lvs.md`.
