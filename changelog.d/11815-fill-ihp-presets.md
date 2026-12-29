- **`klt fill --pdk ihp-sg13g2` / `ihp-sg13cmos5l`** (#11815, additive —
  `schema_version` unchanged). Built-in metal fill presets for IHP-Open-PDK:
  every routing metal is filled on datatype 22 with its own spacing, fill
  sizes, gap, keep-outs (`NoMetFiller`, `nofill`, `slit`, `IND`, `TRANS`) and
  density limits, with no rules file or value flags. Densities count drawing
  and filler minus slits. A layer still under the
  PDK's global minimum after window-by-window filling is topped up where the
  window maximums allow, and each layer reports `global_density`
  (`min_reached`, `max_exceeded`). `Activ` / `GatPoly` fill is not added, and
  the PDK's decks remain the sign-off check. sky130, gf180mcu and `--rules`
  runs are unchanged.
