- **`klt lef-abstract --antenna` emits per-pin `ANTENNA*` properties**
  (#11330). The opt-in traces each `PIN`'s net through the layout -- the
  PDK's own poly, diffusion, contact and via layers, child cells included --
  and writes `ANTENNAGATEAREA` (poly over diffusion), `ANTENNADIFFAREA`
  (contacted source/drain and diode diffusion, the channel and well or
  substrate pickups excluded) and
  `ANTENNAPARTIALMETALAREA` (the net's metal area outside the `PORT`, per
  routing layer), so a router's antenna check sees the gates a hard macro puts
  on a net. Gate and diffusion values are `LAYER`-qualified when a path only
  exists from a higher metal. Computed
  on sky130 and gf180mcu, where the model reproduces the shipped
  standard-cell LEF pin values; other PDKs report `unsupported_pdk`. Every
  `pins[]` entry gains an `antenna` block with the areas written (read back
  from the file) or the reason none were computed. Without the flag the LEF
  bytes are unchanged.
