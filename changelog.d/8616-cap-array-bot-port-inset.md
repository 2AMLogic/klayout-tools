- **`klt gen cap_array` insets `C<i>_BOT` / `C_BOT` into the bottom plate's
  left margin** (#8616, 2026-12-02): the bottom-plate port sits at
  `x_um = margin / 2` (0.25 µm on sky130, 0.30 µm on sg13g2, 0.53 µm on
  gf180mcu) instead of on the plate's very edge, still facing
  `direction_deg: 180`. A `klt gen-compose` via-drop landing pad centred on
  the edge hung half outside the plate, which the PDK's own
  `sky130A.lydrc` reports as `m3.3ab` (wide-metal spacing) while the curated
  `sky130` deck — which does not model that rule — called the same stream
  clean. `klt gen-compose` also inserts an identical landing-pad box once
  per composed cell instead of once per ladder hop or leg sharing it (the
  mixed sky130 block's top cell carried two copies of the `C0_BOT` met3 pad
  and six of the `C0_TOP` one); differently sized pads at one centre are
  both kept, and `klt route` keeps its per-leg emission. `ports[].x_um`
  keeps its name and meaning — only the bottom-plate ports' value moves.
