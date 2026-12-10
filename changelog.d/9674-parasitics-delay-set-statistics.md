- **`klt extract --parasitics-delay DEVICE.TERMINAL` adds a first-order Elmore
  driver-to-sink delay estimate, and `--parasitics-net-pattern` runs gain
  `parasitics.set_statistics`** (#9674; `klt extract` `schema_version`
  unchanged, additive fields only). `--parasitics-delay` (repeatable, request
  field `parasitics_delay`) writes `delay_ps`/`delay_model`/`delay_driver` on
  each `parasitics.nets[]` entry and `delay_ps` on its `terminals[]`, computed
  on the star or `--distributed-rc` ladder the netlist carries; a net with no
  requested driver, or none Elmore applies to, gets `null` plus a warning rather
  than a guessed driver. When a pattern matches more than one layout net,
  `parasitics.set_statistics` gives `min`/`max`/`spread` and the worst adjacent
  pair (natural-sorted net-name order, anonymous `\$<n>` nets by attachment) of
  `c_ff`, `r_ohm` and `delay_ps`; matched nets with no RC row count and are
  listed in `excluded_nets`. Report only: the written netlist and every existing
  field are unchanged.
