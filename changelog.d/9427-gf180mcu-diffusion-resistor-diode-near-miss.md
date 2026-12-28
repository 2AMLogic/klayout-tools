- **`klt extract --deck gf180mcu` no longer reports a diode near miss on the
  heads of a correctly extracted `nplus_u` / `pplus_u` diffusion resistor**
  (#9427, 2026-12-08). The two heads are n+ (or p+ in Nwell) diffusion with a
  contact and no gate -- the shape the `diode_nd2ps_06v0` / `diode_pd2nw_06v0`
  near-miss detector looks for -- so every such resistor (#9403) came with
  "2 candidate ... regions ... extracted as no device at all", although the
  heads are that resistor's own `C` terminals. The detector's "already
  explained by another recognised structure" filter now also claims a
  recognised plain diffusion resistor's terminal region, the way it claims a
  MOS active island and well/substrate taps. Only those heads are excused:
  bare implanted diffusion with a contact and no `diode_mk` or resistor mark
  drawn beside a resistor is still reported, and now as one candidate rather
  than three. `device_counts`, nets and parameters are unchanged, and the
  poly resistor classes were already warning-free and stay so. Who is
  affected: gf180mcu layouts that draw `nplus_u` or `pplus_u` -- their
  `warnings[]` loses that one line.
