- **gf180mcu: high-sheet-rho poly resistors inside DNWELL extract as `ppolyf_u_<n>k[_6p0]_dw`** (#8355, 2026-12-02).
  JSON-visible change to `klt extract` `devices[]`/`device_counts` and `klt lvs`
  for layouts with a `Resistor`-marked poly resistor near DNWELL (12/0). A body
  fully inside DNWELL used to produce no device at all. It now extracts as
  `ppolyf_u_1k_dw`/`_2k_dw`/`_3k_dw`, or `ppolyf_u_<n>k_6p0_dw` inside Dualgate,
  selected by `poly_res` as the foundry runset does with
  `consider_dn_dw_features=true`. SAB is not required inside DNWELL. Its
  third terminal `w` is the DNWELL net, which a contacted N+ tap (Comp and
  Nplus inside DNWELL, outside LVPWELL and RES_MK, and not touching Poly2)
  names; it is no longer the substrate. The well and tap are only set up when
  a `_dw` body exists, so layouts without one keep their nets. A body that crosses the DNWELL edge used to extract as a shorter
  substrate resistor (750 or 500 ohm for a 1,000 ohm body). It now extracts no
  resistor, like the runset, and the existing unclaimed-marker warning
  reports it. A well beside the body or touching its edge leaves the
  substrate resistor unchanged. The `subckt-call` reference converter accepts
  the six `_dw` names without a `device_map` and computes R from `r_length` and
  `r_width`. `sm141064.ngspice` has no model for them, so simulation netlists
  do not bind them.
