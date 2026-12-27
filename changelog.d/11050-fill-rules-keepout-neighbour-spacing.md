- **`klt fill --rules` keeps a per-marker distance and a per-layer neighbour
  spacing** (#11050). An `exclude_layers` item may be
  `{"layer": [l, d], "spacing_um": f}` to keep fill `f` away from that marker
  (a plain `[l, d]` still lets fill touch it), and a new `spacing_to`
  `{"l/d": f}` names neighbouring drawing layers whose shapes -- drawn, the
  fill on their fill layer(s), and the fill an earlier entry of the same run
  added -- the entry's fill keeps `f` from. The distance holds both ways
  between two entries (the larger where both name each other), whichever is
  listed first, and a neighbour's fill counts even when `--layers` leaves its
  entry out of the run. The report adds `exclude_spacing_um` and `spacing_to`;
  `exclude_layers` stays a list of `"l/d"` strings. A bad distance, a
  malformed item or key, an entry naming its own drawing layer in
  `spacing_to`, or a `spacing_to` key naming another entry's fill layer exit
  `1` with a message naming the entry. No process data was added.
