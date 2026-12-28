- **`klt lvs` reads a sky130 metal resistor's model-only `R` card under `reference.form: "subckt-call"`** (#9293, 2026-12-07).
  A schematic netlist instantiates sky130's drawn metal resistors
  (`res_generic_m1`..`m5`) as a primitive `R` card carrying the PDK's `.model`
  name, `R1 a b sky130_fd_pr__res_generic_m1 W=0.14 L=1000 m=1`, because those
  classes have no `.subckt` to call. The plain-card rewrite only matched the bare
  class token, so `klt lvs` refused such a reference with `Can't find a value
  for a R, C or L device` and then recommended the two settings the request
  already carried. The card now rewrites to the value-bearing form exactly as
  `res_generic_m1` does, so a `klt extract --deck sky130` netlist of a marked
  metal resistor compares against its schematic: a 6 µm × 1 µm Metal1 resistor
  reaches `match`, with the `0` placeholder disclosed as
  `device.placeholder_value`, or with the deck's `rsh · L / W` when
  `options.compare_parameters` names `R` for the class. The `sky130_fd_pr__`
  prefix is derived from the deck's own resistor bindings, so gf180mcu and
  sg13g2, whose bindings are the class names, accept no other spelling and are
  unchanged. A `0` in the fourth slot, `R1 a b 0 sky130_fd_pr__res_generic_m1
  W=1 L=6`, is the explicit value zero on a class with no bulk terminal
  (sky130 `res_generic_m1`..`m5`, sg13g2 `res_metal1`/`res_metal2`) and the card
  is left as written, two-terminal; it stays a grounded bulk pin on a class a
  `.subckt` can give one. When a valueless card still fails under a request that
  already has both settings, the error now names the model of the card the
  reader rejected, found from the location the reader reports so a card the
  rewrite already fixed is never blamed, and the classes the deck does cover,
  instead of implying a missing setting. New modules
  `netlist_plain_r_cards.py` and `lvs_reference_parse_hint.py` hold the logic
  (file-size ratchet); no JSON field changes.
