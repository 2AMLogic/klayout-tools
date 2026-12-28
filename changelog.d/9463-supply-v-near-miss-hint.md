- **`klt sim`: a `corners.supply_v` key that drops or mistypes its source's type letter is now named as a near-miss** (#9463).
  A `supply_v` key is the voltage source's full element name: a source `Vclkhi`
  is keyed `vclkhi`, and a bare `clkhi` addresses nothing — ngspice-47 only logs
  `Error: no such device or model name clkhi` and simulates the nominal value in
  every corner. Over a fully resolved include closure the existing unknown-key
  refusal now ends in `did you mean 'vclkhi'?` (also for a different type letter,
  `iclkhi`). When an `.include`/`.lib` reference cannot be resolved on the host,
  absence cannot be proven, so the key is still accepted; a key that names no
  readable element while a readable voltage source is such a near-miss is now
  reported as a report-level `supply_v_near_miss` warning in `diagnostics[]`
  (with `key` and `candidates`), in `--dry-run` as well as in a real run.
  The same issue also locates the `ngspice_fatal` it was reported with: for an
  `Error in netlist line no. N` abort the message now carries the cause ngspice
  prints on the first non-blank line after the location (`Undefined parameter
  [foo]`). ngspice-47 separates the two with a blank line, which the previous
  adjacent-line read never crossed, and it does not echo the offending card
  itself, so no card text is reported.
