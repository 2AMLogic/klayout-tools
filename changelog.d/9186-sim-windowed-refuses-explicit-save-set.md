- **`klt sim` refuses a `measurements[].windowed` entry beside an explicit
  save set** (issue #9186): ngspice lifts the entry's expanded `par('...')`
  card onto a helper vector it names itself (`v(pa_00)`, numbered in deck
  declaration order), and under `options.save_mode: "netlist"` or
  `options.save_vectors` that vector is not in the saved set, so the
  measurement errored on every corner (`no such vector as 'v(pa_00)'`) with
  a remedy the request could not follow -- the helper's name is not part of
  the request, and a `par()` card in the netlist body shifts the number.
  The combination is now refused at request time (exit 1, `--dry-run`
  included, before any corner or batch job), naming the measurement and two
  remedies: omit the option (the default `save all` keeps the helper
  vector), or expose the expression as a named node (`B` source plus
  `.save v(<node>)`) and grade it with a plain card that keeps the entry's
  own reduction (`MIN`, `MAX`, `AVG`, `RMS` or `PP`; the refusal message
  fills it in, since an `AVG` card for a `max` entry grades a different
  quantity). A windowed entry with
  the default options or `save_mode: "all"` is unchanged, plain `.meas`
  cards beside either option are not linted, and the Xyce and
  `analysis_steps[]` refusals keep their messages. See `docs/cli/sim.md`,
  "Windowed transient expression reductions".
