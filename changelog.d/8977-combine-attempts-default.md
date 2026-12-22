- **`klt lvs` retries `combine_devices` up to 25 times by default (was 5), and an
  exhausted `device.combine_incomplete` warning names the option to raise**
  (#8977). A caller reported that 0.9.2 combined a flat ~3,600-device block on
  every run while 0.10.0 ended `status: "inconclusive"` with
  `device.combine_incomplete` on 6 of 9 fresh-process runs at the default
  budget of 5, and that `combine_devices_max_attempts: 25` combined on 6 of 6.
  That is the value that worked on one input, not a derived threshold: the
  exhaustion rate still depends on netlist size and shape. Retries run only
  after an attempt raises, so a run that combines on its first attempt pays
  nothing for the larger budget; one that keeps raising costs up to 25
  `combine_devices()` passes instead of 5. When the budget is exhausted after
  more than one attempt, the warning's `description` now closes with "Raise
  options.combine_devices_max_attempts (was 25) and re-run ...", on both the
  `options.combine_devices` and `options.combine_devices_per_circuit` paths.
  With the option omitted, the report's `options.combine_devices_max_attempts`
  echo is now `25`.
