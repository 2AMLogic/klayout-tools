- **`klt lvs` on the curated gf180mcu deck compares Metal4 `rm4` and Metal5
  `tm11k` resistors in one run** (#8462, 2026-12-01, `klt lvs`
  `schema_version` unchanged, no field added or removed, no source change).
  A bank mixing a drawn Metal4 resistor with a top-metal one had no single
  pinned deck that read both classes: the PDK runset isolates every `tm*`
  terminal (#8371) and, before #8362, the curated deck could not read an
  `rm4` card, so the consumer withheld its `resmet_m5` and `vdaisy_v4`
  reference structures. Since #8362 the curated deck carries `rm4` beside
  the `tm*` flavour set; this change pins that on `main` with
  `tests/test_lvs_gf180mcu_rm4_tm.py`. The mixed cell, a shared net through
  a Via4 stack and the alternating Metal4 / Via4 / Metal5 chain (one minimum
  Via4 per turn) each read `status: match`; a doubled reference length, an
  `rm4` ↔ `tm11k` class swap, an open body, a deleted Via4 and a `tm11k`
  reference under the default `metal_top` each read `mismatch`.
  `docs/cli/lvs.md` now records the exact request and states the two options
  it depends on, each a measured false pass when left out:
  `options.anchor_top_level_pins: true` (without it the class swap and a
  deleted Via4 under a port read `match`) and `options.compare_parameters`
  naming `L`/`W` (resistor geometry is otherwise not compared, so a doubled
  length reads `match`). Needs a release containing #8362 (`c417cb7bf`);
  `v0.9.2` does not.
