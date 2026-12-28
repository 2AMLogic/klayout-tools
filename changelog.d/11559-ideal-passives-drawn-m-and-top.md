- **`klt lvs`: a `reference.ideal_passives` R/C binding can state the drawn
  multiplicity (`m`) and a capacitor's plate order (`top`) on the IHP
  runsets** (#11559, additive; no `schema_version` bump). A schematic card for
  one large value -- `C1 a b 100p m=1` -- laid out as N parallel PDK units
  carried `m=1` onto the native card while the layout extracts one folded
  device with `m=N`, and a symmetric schematic `C` said nothing about which
  node is the drawn top plate, which the runset's `mim_top`/`mim_btm`
  terminals do not swap; the only route to a verdict was hand-written native
  cards. An R or C binding now takes `m`, a positive integer as a JSON number
  or a decimal string, which replaces the card's own `m`; a `cap_cmim`
  binding also takes `top`, the card's node the layout draws as the top
  plate, which is written first (a card already in drawn order is left as
  is). A binding without the keys writes the same card as before. A
  non-positive, fractional, boolean or non-numeric `m`, or a `top` that is
  not one of the card's two nodes as spelled, is a request error (exit 1)
  naming the line, circuit and instance. `top` is refused for `R`; an `L`
  binding takes neither key, since the reader ignores `m` for an inductor.
  Both keys are echoed in `reference_conversion.ideal_passives` and replayed
  by `--check --rerun`. Live-verified with klayout 0.30.12 on the pinned
  `sg13g2.lvs`, on a labelled block holding a 16-unit `cap_cmim` bank and a
  reversed single unit: with neither key the block reads `device.unmatched`
  and `net.unmatched`; with only `m`, the reversed card reads
  `device.connectivity`; with only `top`, the bank's card reads
  `device.property`; with both, the block matches and replays without drift.
  `sg13cmos5l.lvs` shares the reader but refuses the MIM, Vmim and Metal5
  layers before the compare, so the live check is `sg13g2` only.
