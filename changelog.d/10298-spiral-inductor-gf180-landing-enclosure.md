- **`klt gen spiral_inductor`: GF180MCU via landings satisfy the native
  `Vn.3d`/`Vn.4c`** (#10298). The foundry runset wants 0.06 µm of metal beside
  any via-cut side it overlaps by under 0.04 µm; the curated `gf180mcu` deck
  transcribes neither rule, so `klt drc --deck gf180mcu` reported these
  landings clean. The landing's enclosure on gf180mcu is now 0.04 µm instead
  of the deck's 0.01 µm plus a grid step, so every side of every cut on both
  metals clears the conditional threshold: the single-ended underpass (which
  used to stop 0.015 µm beyond its array's far end), the `symmetric_ct` leads,
  the bridge, the tap lead and the winding ends. On gf180mcu the minimum
  `width_um` is now 0.86 µm (0.81 µm before) and a 3x3 array starts at 1.38 µm
  (1.33 µm); a 4x4 array starts at 2.20 µm (2.15 µm at the large-array pitch).
  A narrower request is rejected naming `Vn.3d`/`Vn.4c`. Other families are
  unchanged. See `docs/cli/gen.md`.
