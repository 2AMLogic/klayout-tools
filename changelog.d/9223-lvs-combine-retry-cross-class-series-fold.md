- **`klt lvs` rejects a cross-class device fold whose old net signature has
  vanished** (#9223). When `options.combine_devices` retries on a
  `Netlist.dup()` copy, KLayout could fold a device of one class into a device
  of another through a series connection (an inductor absorbed by a
  capacitor), and the result was adopted as a clean combine because the #3019
  check only saw a class that vanished from nets another class still occupied.
  Each attempt's devices-per-class totals are now compared before and after
  the combine; a circuit whose totals moved discards the attempt and
  resamples within the existing budget, and an exhausted budget still reports
  `device.combine_incomplete`, now also describing folds between classes that
  did not share nets. Additive; no `schema_version` bump. See
  `docs/cli/lvs.md`'s `device.combine_incomplete` section.
