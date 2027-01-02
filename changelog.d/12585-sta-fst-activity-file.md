- **`klt sta` reads an FST switching-activity file** (#12585):
  `constraints.power_activity_file.path` accepts the FST that
  `klt functional-verification` writes on Icarus with `options.trace: true`,
  so the two chain without `fst2vcd`. The format is told apart by content. An
  FST gives the same signals, rates, duties and clock period as the VCD of the
  same simulation, including across a `$dumpoff` / `$dumpon` interval (exit 1
  where the file leaves open which values of that time step were recorded),
  and is reported as `"fst"` in `power_basis.activity_source` and
  `activity_file.format`. Reading one needs the `klt-wave` binary: the `wave`
  extra now requires `klt-wave-native` 0.1.1, whose new `klt-wave vcd` mode
  does the conversion, and a request without it is exit 1 with the install
  remedy. VCD and SAIF input is unchanged apart from the wording of the
  "not a VCD, SAIF or FST file" error.
