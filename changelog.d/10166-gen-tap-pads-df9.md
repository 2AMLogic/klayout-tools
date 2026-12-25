- **`klt gen mos_array`/`diff_pair` on gf180mcu draw their ringless tap pads
  0.45 µm square, clearing the PDK's `DF.9`** (#10166; no `schema_version`
  bump — a geometry change, no field added, renamed or removed). With
  `add_guard_ring: false` both generators draw
  contacted well/substrate tap pads around the footprint (issue #3648) that
  borrowed the guard ring's 0.42 µm band width: 0.1764 µm² of `Comp`, under
  the 0.2025 µm² minimum of the native `gf180mcu.drc` runset's `DF.9`
  (`comp.not(otp_mk).with_area(nil, 0.2025.um)`, DRM 7.5), so every block
  built from them carried one `DF.9` marker per pad under the PDK's own deck
  -- four on each default cell -- while `klt drc --deck gf180mcu` reported
  `clean`, because the curated deck does not transcribe `DF.9`. The pad now
  has its own per-family side (`_PDK_TAP_PAD_UM` in
  `klayout_tools.gen_tap_pads`), 0.45 µm on gf180mcu: the smallest
  0.005 µm-grid square at or above the minimum (the deck flags "less than",
  so exactly 0.2025 µm² passes). Each pad's implant, the pfet well,
  `bbox_um` (up to 0.03 µm further out per side on the default cells) and
  its `TAP_PAD<k>` port (`x_um`/`y_um` at the new pad centre, `width_um`
  0.45) follow the pad box. Under the native deck the ringless cells now
  report only the die-level density rules a bare cell draws (`DCF.1b`,
  `M1.4`–`M5.4`, `MT.3`, `PL.8` on `gf180mcuD`); nothing else moved. Cells
  that draw a guard ring and every other PDK family are byte-for-byte
  unchanged. A native-deck regression, `tests/test_gen_tap_pads_native.py`,
  now runs in CI's `native-extraction-cross-check` job. See
  `docs/cli/gen.md`, "Tap pads on gf180mcu".
