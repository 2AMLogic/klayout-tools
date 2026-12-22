- **`klt lvs` keeps the `device.implausible_dimensions` warning when two
  device classes of one netlist report the same `DeviceClass.id()`** (#9470,
  2026-12-08; no `schema_version` change, no field added or removed). The
  per-class W/L table behind the warning was keyed on `DeviceClass.id()`,
  which a copied class (a `Netlist.dup()` clone) carries uninitialised, so
  two classes of one netlist can report the same one. When a MOS class
  shared its id with a later-iterated class declaring no `W`/`L` (the
  gf180mcu deck's empty `bjt`), the MOS entry was overwritten and the
  metre-scale warning silently disappeared for every MOS device of that run,
  depending on the heap. The table is now keyed on the class name, which is
  unique per netlist.
