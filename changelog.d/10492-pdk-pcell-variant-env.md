- **`klt gen --pdk-pcell` supplies `GF_PDK_OPTION` to gf180mcu's vendor PCells
  from the variant `--pdk` resolved** (#10492; additive — **no**
  `schema_version` bump). `cap_mim` and `metal_resistor` read
  `os.environ["GF_PDK_OPTION"]` while drawing. The PDK's own KLayout autoload
  macro sets it; klt imports the packages without that macro, so `klt gen
  --pdk gf180mcuD --pdk-pcell gf180mcu_klayoutapi/cap_mim` exited `1` with
  `KeyError: 'GF_PDK_OPTION'` unless the caller exported the variable by hand,
  although `--pdk` had already named the variant. klt now sets it to the
  variant's option letter (`D` for `gf180mcuD`, `A` for `gf180mcuA`) when it is
  unset, for the duration of the vendor draw only: the value is removed
  afterwards, so a later draw for another variant in the same process gets its
  own. A value the caller exported is left alone and reaches the PCell
  unchanged; when it disagrees with the resolved variant the cell is still
  drawn for the exported option and `warnings` names both values. A gf180mcu
  PCell that fails while drawing now ends its error with the variable, the
  value the PCell saw and where it came from. Within one process, KLayout
  answers a request from a live variant with the same parameters without
  running the vendor PCell again, so the variable is not read: a gf180mcu
  request can reuse a live variant only when its geometry matches a validated
  draw for the same option. This check also covers in-place library refreshes.
  A failed draw releases its layout so the caller can correct the option
  and retry while handling the error. `docs/cli/gen.md` documents the
  variable, and that gf180mcu's resistor PCells describe `l` as "Width" and
  `w` as "Length", which is how `ppolyf_u_high_Rs_resistor` extracts.
