- **`klt lvs` (`klayout-runset`, `sg13g2.lvs`, `reference.form: "subckt-call"`) keeps `M`/`C`/`R` cards that are already native in the reference netlist as written when `reference.deck` is set** (#8983).
  With `reference.deck: "sg13g2"` the generic conversion used to claim such a card, whose
  last positional token is `cap_cmim`, `rppd`, `rhigh`, `rsil` or a `sg13_{lv,hv}_{n,p}mos`
  model, as it claims a call: the MOS model became `nfet`/`pfet`, which no runset class
  matches; a valueless `cap_cmim` card became `A=`/`P=` with no `w`/`l`, the shape
  `min_caps(1e-18)` purges; and a poly resistor lost `m`/`b`/`ps` and gained a positional
  `0`, so a grounded-body `R3 e f 0 rppd` read as `R3 e f 0 0 rppd`. The card now reaches
  the runset's own reader exactly as it does without `reference.deck`. On the PDK's
  `res_devices/rhigh` unit control, whose hand-written `sg13_lv_nmos` card was the one
  device lost, `counts.devices` (layout / reference / matched) goes `90 / 90 / 89` to
  `90 / 90 / 90` and the findings are the control's own again, as without the field.
  A card whose model an explicit `reference.device_map` entry names still takes the
  generic conversion, and `reference_conversion` is unchanged.
