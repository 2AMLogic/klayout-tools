- **gf180mcu `klt drc` checks the Poly2 end cap, field-Poly2 space and COMP
  overhang rules (`PL.4`, `PL.5a`/`PL.5b`, `DF.6`)** (#12046). A MOSFET drawn
  with a gate stripe ending flush with COMP, or with field Poly2 abutting COMP,
  used to report no rule about it. Six rules are new, a 3.3 V and a 5 V/6 V one
  of each: `poly2.endcap.comp.1`/`.mv.1` (0.22 um),
  `poly2.separation.comp.1`/`.mv.1` (0.10 / 0.30 um) and
  `comp.enclosing.poly2.1`/`.mv.1` (0.24 / 0.40 um). Their ids leave
  `coverage.unmodeled_rules`, so a layout that violates them no longer reports
  clean. COMP touching the 10 V LDMOS `MVSD`/`MVPSD` markers is not checked by
  these rules (Poly2 is clipped at them, as in the foundry deck); see
  `docs/cli/drc.md`. `DerivedLayer` context stages also accept
  `"overlapping"`. The gf180mcu `examples/dogbone-terminal/` device had a
  0.06 um gate end cap, short of `PL.4`; it is now drawn at 0.22 um.
- **gf180mcu `esd_device` and `diff_pair` geometry changes to meet `PL.5a`**
  (#12046). `esd_device`'s gate landing pad abutted the diffusion; it
  now stands 0.35 um off, so the device is taller and `M1_G` moves up. The
  guard ring (or ring-less tap pads) of `esd_device`, `diff_pair` and
  `mos_array` keeps at least 0.3 um from the gate Poly2 above and below. For
  `esd_device` and `diff_pair` the bottom side is therefore at least 0.55 um
  from the device body (0.05 um further out at the default `ring_padding_um`);
  `mos_array` geometry moves only when `ring_padding_um` is below 0.4 um.
  `--list-rules` reports a derived operand's `outside_layers` when set.
