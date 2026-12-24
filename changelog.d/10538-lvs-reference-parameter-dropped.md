- **`klt lvs`: a reference instance parameter the `subckt-call` conversion drops is now disclosed** (#10538).
  With `reference.form: "subckt-call"` the conversion carries a device card's
  geometry and expands or checks a multiplier; every other instance parameter
  was dropped with nothing in the report naming it. `par=2` on a gf180mcu MIM
  capacitor card, `s=2` on a `ppolyf_u_1k` card (which doubles the simulated
  resistance) and a name no model defines all returned the same `match` as the
  card without them. The report now carries `reference_parameter_coverage`:
  per device class, the instance parameters the conversion read, the ones it
  ignored by a stated rule and the ones it dropped. Each class that dropped
  any parameter adds one entry of a new category,
  `reference.parameter_dropped`, naming every dropped parameter and the
  cards that state it. The entry is a warning by default and never
  changes `status`. `options.strict_reference_parameters: true` makes it an
  error that forces `status: "mismatch"`; the option is echoed only when on
  and replayed by `klt lvs --check --rerun`. The ignored list is the one the
  conversion already documented for MOS cards: the parasitic estimates
  `ad`/`as`/`pd`/`ps`/`nrd`/`nrs`/`sa`/`sb`/`sd` and non-unit `mult`. They are listed
  and raise no entry, so a reference whose MOS cards carry only those keeps
  its counts. An existing `subckt-call` report whose reference states any
  other unread parameter gains one warning per such device class, and
  `mismatch_count` and `category_counts` grow by that entry. A multiplier the
  conversion checks but does not use (`m=0.5` on a resistor, where only a
  value above 1 is refused) and a diode's `pj` beside `perim` count as
  dropped too. Unit counts and a bipolar `m` that repeats its emitter count
  (`mult`) are reported as read. Applies to `"engine": "klayout"` and `"netgen"`.
