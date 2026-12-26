- **`klt lvs`: a secondary device parameter no longer vetoes an
  `options.parameter_tolerance` snap** (issue #11239; opt-in behaviour
  change, no `schema_version` bump). `kdb.NetlistComparer` compares a device
  pair's primary parameters only, but the snap-and-recompare behind
  `options.parameter_tolerance` treated every differing parameter as a
  candidate and let any out-of-tolerance one veto the pair. A secondary
  parameter a reference card never states (`is_primary == false`: a MOS
  class's `AS`/`AD`/`PS`/`PD`, a resistor's `L`/`W`/`A`/`P`) reads `0`
  against the layout's measured value, a relative delta no tolerance can
  absorb. So an inline extraction (`layout.file` + `deck`) whose reference
  `M` card omitted the four junction parameters reported a false
  `status: "mismatch"` on a `W` inside the tolerance, unless the card stated
  all four or `options.compare_parameters` scoped the class to `["W", "L"]`.
  Such a parameter is now skipped instead: it is not snapped, gets no
  `device.parameter_tolerated` entry, and does not decide the pair. The rule
  keys on the class's own primary flag, read after every request-side hook,
  so a stated-but-wrong secondary value is not compared either and naming
  the parameter in `options.compare_parameters` restores both the compare
  and the veto. A primary parameter outside the tolerance still leaves its
  pair alone, and a secondary parameter inside the tolerance is still
  snapped and disclosed. A resistor's unverified `L`/`W` remain disclosed by
  the `device.geometry_not_compared` warning. Verdicts move only for
  requests that set `options.parameter_tolerance`; the default exact
  compare is unchanged. See `docs/cli/lvs.md`,
  "`device.parameter_tolerated`".
