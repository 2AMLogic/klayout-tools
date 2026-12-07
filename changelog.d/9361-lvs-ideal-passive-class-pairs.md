- **`klt lvs` compares an ideal schematic passive with a deck-typed layout passive** (#9361).
  A schematic that draws a resistor or capacitor as an *ideal* element
  (`R1 a b 300k`, `C1 a vss 100f`), which KLayout's reader files under its
  generic `RES`/`CAP` class, could never reach `match` against a layout whose
  extracted netlist carries the same device under the PDK's own class name:
  `NetlistComparer` pairs device classes by name only, and the report collapsed
  into a `device.class`/`device.unmatched` cascade. Three request-level
  mechanisms now close that gap, each disclosed and none of them silent.
  `options.device_class_pairs` (`{"<layout class>": "<reference class>"}`)
  declares two classes to be the same device and is applied through
  `NetlistComparer.same_device_classes` before every `compare()` pass; every
  pair emits a `severity: "warning"` `device.class_paired` entry, a class name
  that does not resolve on its own side is an application error, the mapping is
  echoed under `options.device_class_pairs` (present only when given) and
  replayed by `--check --rerun`, and the `netgen` engine refuses the option.
  `options.compare_parameters` accepts an **empty list** for a class, meaning
  compare no parameters at all (topology only), with the usual
  `device.parameter_excluded` disclosure per parameter that was being compared;
  a class one side of a declared pair names is scoped on both sides of the pair,
  and the pair's parameters are otherwise still compared, so a reference carrying
  a real value still has it checked and `options.parameter_tolerance` still
  applies — on a minimal cell too, where the issue #282 recovery of a
  `device.property` finding from the unmatched cascade and the tolerance snap
  honour a declared pair as if the two classes shared a name. The
  `reference.form: "subckt-call"` placeholder exclusion of issue
  #1907 now also covers a `layout.form: "subckt-call"` conversion: a `0` the
  layout conversion wrote into a resistor/capacitor card's value slot is
  excluded from the compare when every layout instance of the class reads `0`,
  and disclosed as a `device.placeholder_value` entry with `side: "layout"`
  carrying `placeholder_side` and the reference's uncompared `reference_values`.
  So a Magic-style resistor call, converted with `layout.device_map` to the
  schematic's class and reconciled with `reference.device_bulk`, reaches `match`
  against an ideal card with `compare_parameters: {"RES": []}` where it reported
  `device.property` on `r`/`l_um`/`w_um` before. A genuine value difference is
  still an error, a structural defect on a paired class is still a mismatch, a
  coincidental `0` beside a real value is still compared, and a request that
  uses none of the three is unchanged. New category `device.class_paired`; new
  modules `lvs_device_class_pairs.py`, `lvs_comparer_setup.py` and
  `lvs_placeholder_values.py` hold the logic (file-size ratchet); additive
  JSON fields, no `schema_version` bump.
