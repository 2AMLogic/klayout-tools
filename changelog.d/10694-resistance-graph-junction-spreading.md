- `klt extract --resistance-graph` and `klt pex --resistance-graph` overstate much less the resistance where a narrow wire opens into wide metal with no contact at the junction. The mesh is now graded at each such junction, as it already is around a contact narrower than its conductor (#10682). A 0.22 µm wire entering the middle of a 10 × 10 µm plate's side reads 11.56 squares instead of 32.44 (a uniform mesh converges to about 11.3). A bend or a T between parts of one width is not graded, so a straight strip between full-width ports keeps its exact `Rs * L / W`. The lines come out of the same budget and limits as contact grading, so a net that fits the graph caps without grading still solves. Graph resistances, `nodes` and `edges` change on nets with such a junction.
  With `--resistance-network`, labels on opposite sides of the junction can
  now pass the point-label tolerance check. The emitted `.SUBCKT` then has
  separate ports, the extracted resistance replaces any declared tie between
  them, and `network.pin_labels` lists the pins with `separate_pins: true`
  and a `null` reason. (#10694)
