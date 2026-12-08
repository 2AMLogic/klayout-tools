- **`klt lvs` no longer reports a device property mismatch, run to run, on
  an unchanged `combine_devices` layout** (#9451): KLayout's
  `combine_devices()` runs one combination pass per device class of the
  netlist and selects each pass's devices by an internal id
  (`DeviceClass.id()`) that a copied class -- the extractor's, and every
  `Netlist.dup()` clone -- carries uninitialised, so whether two classes
  share an id depends on the heap. When they do, one class's pass folds the
  other's devices with its own combiner: on the gf180mcu Schottky fixture
  the empty `nfet` class's MOS combiner folded four parallel `sc_diode`
  devices to `A=12.4, P=164.96` (`A` read as a gate length and kept, `P` as
  a gate width and summed) where the diode combiner gives `A=49.6`, and the
  compare reported `device.property` plus two refused top-level pin anchors
  on about one run in ten -- `1 failed, 85 passed` on a five-file test set,
  `86 passed` on the next. `klt lvs` now switches off the combination
  passes of the device classes without devices and rebuilds all but one of
  the device classes that carry devices and share an id on freshly
  constructed classes, before every combine and on the netlist that call
  runs against (a retry's copy included; `options.combine_devices_per_circuit`
  gets the same guard). The earlier rebuild keyed on classes having devices
  on the same nets (issue #3019), which missed a pairing whose terminal
  lists differ as well as every empty class. Measured on 200 `run_lvs`
  runs of the fixture per arm: 29 mismatches without the guard, none with
  it, in 44 and 32 runs respectively whose ids collided. A rebuilt class's
  emptied original (renamed `<class>__renewed`, since KLayout refuses to
  remove a class from a copied netlist) is no longer reported as a
  `topology` warning that a class has no counterpart: whether a run needs a
  rebuild depends on the heap, and the report must not. That is the one
  report change, and it only removes such a warning; `status`,
  `device.combine_incomplete` and every other entry are unchanged. The
  assertion in `tests/test_extract_gf180mcu_sc_diode.py` now prints the
  whole report on failure instead of a truncated dict. Docs:
  `docs/cli/lvs.md`'s "Cross-class folds" paragraph.
