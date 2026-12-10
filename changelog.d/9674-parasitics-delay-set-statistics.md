- **`klt extract --parasitics-delay DEVICE.TERMINAL` adds a first-order Elmore
  driver-to-sink delay estimate, and `--parasitics-net-pattern` runs gain
  `parasitics.set_statistics`** (#9674; `klt extract` `schema_version`
  unchanged, additive fields only). `--parasitics-delay` (repeatable, request
  field `parasitics_delay`) writes `delay_ps`/`delay_model`/`delay_driver` on
  each `parasitics.nets[]` entry and `delay_ps` on its `terminals[]`, computed
  on the star or `--distributed-rc` ladder the netlist carries; a net with no
  requested driver, or none Elmore applies to, gets `null` plus a warning rather
  than a guessed driver. When a pattern selects more than one net,
  `parasitics.set_statistics` gives `min`/`max`/`spread` and the worst adjacent
  pair (natural-sorted net-name order) of `c_ff`, `r_ohm` and `delay_ps`. Report
  only: the written netlist and every existing field are unchanged.
