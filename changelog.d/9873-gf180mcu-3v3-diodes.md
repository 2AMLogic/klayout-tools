- **`klt extract` / `klt lvs --deck gf180mcu` recognise the 3.3 V junction
  diodes `diode_nd2ps_03v3` and `diode_pd2nw_03v3`** (#9873). Only the 6 V
  classes were modelled, so a 3.3 V antenna diode extracted as nothing and an
  open connection to it passed LVS. The new classes follow the foundry deck's
  `ncomp_lv` / `pcomp_lv`: marked diffusion outside `Dualgate` and `v5_xtor`.
  A near-miss warning no longer names a diode class for geometry another
  class recognised, and of two classes that nearly match it names the closer
  one. It now judges each unclaimed junction on its own, so a `diode_mk`
  shared with a recognised diode no longer reads as missing and two junctions
  with different faults each get a warning. Who is affected: gf180mcu layouts that draw `diode_mk` without
  `Dualgate` -- `device_counts` gains these diodes, so an LVS reference that
  had them removed must list them again.
