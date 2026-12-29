- **`klt gen` caps every sky130 poly contact it draws with `npc`, and the
  curated `sky130` deck enforces `licon.15`** (#11397, additive). The
  plain `res_generic_po` flavour drew its end contacts with no `npc`, which
  sky130's `licon.15` asks `0.1` µm around every `licon` on `poly`; the
  precision flavours' whole-unit `npc` box (issue #3077) already covered
  theirs. `res_array` now resolves the same `npc` plumbing `mos_array`/
  `diff_pair` carry and caps each cut of every flavour (`0.1` µm, nearer
  caps merged for `npc.2`), straight, folded, series and serpentine alike;
  other families and `metal_level` streams are byte-identical, and a
  precision flavour's six abutting unit boxes are now written as the one
  merged polygon they always formed geometrically. `esd_device` with
  `gate_contact` likewise drew its gate licons bare and now caps them. The
  deck transcribes
  `licon.15` as `licon.enclosed.npc.1` (`operand_enclosed`, `licon & poly`
  in `npc`, a poly licon with no `npc` at all included) and `licon.15`
  leaves `coverage.unmodeled_rules` (168 rules; new deck hash). The
  `gate_contact` contract is unchanged: the generator caps the poly
  contacts it draws, and a contact landed by hand on a bare-poly
  `mos_array`/`diff_pair`/`esd_device` gate port is the lander's to cap
  (`docs/cli/gen.md`).
