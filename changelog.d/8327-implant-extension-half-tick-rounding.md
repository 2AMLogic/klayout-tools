- **`klt drc` implant-extension rounding now follows the foundry deck's
  half-up tie rule, which flips two gf180mcu verdicts on half-tick grids**
  (#8327, #8401, 2026-12-06; `klt drc` `schema_version` unchanged, no field
  added or removed): the implant-extension runner converted the strict
  `pplus.enclosing.comp.1` threshold (0.16 µm) and the 0.429 µm `PP.5dii` band
  with Python's `round()` (half to even) while `drc_edge_band` and the far
  branch used `_foundry_dbu`'s half-up rule (KLayout DRC's own tie rule). All
  conversions now go through `_foundry_dbu`, so a layout whose database unit
  puts the threshold or the band exactly on a half tick is measured the way
  the pinned `pplus` runset measures it. Two supported layouts change from
  clean to one `pplus.enclosing.comp.1` marker, and both then agree with the
  foundry deck: (1) at 0.0128 µm/DBU, where 0.16 µm is 12.5 ticks, a `Pplus`
  edge extending 12 ticks (0.1536 µm) beyond a tap inside `NWELL` is now a
  violation (the deck reports `PP.5b` and `PP.5dii` on that edge); (2) at
  0.002 µm/DBU, where the 0.429 µm band is 214.5 ticks, a `PCOMP` edge whose
  `NWELL` starts 215 ticks (0.430 µm) away now lies on the band and its
  0.080 µm `Pplus` extension is held to 0.16 µm (the deck reports `PP.5dii`).
  Neighbouring layouts keep their verdicts (11/13 ticks at 0.0128 µm/DBU;
  213/214/216 ticks at 0.002 µm/DBU), and nothing changes at the
  0.001/0.005/0.01 µm grids; both boundaries are pinned by public `run_drc`
  regressions with controls on each side. Detect the drift with
  `provenance.deck` (sha256), not `klt --version`. Also in this change: a
  `selection: "far"` implant-extension rule with no `butted_spec` now fails
  validation with a `DrcError` naming the rule instead of reaching a dead
  runner branch (no shipped deck declares one).
