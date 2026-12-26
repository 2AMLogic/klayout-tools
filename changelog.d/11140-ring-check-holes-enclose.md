- **`klt ring-check` accepts tie-bar rings and can assert that devices are
  enclosed** (#11140). `--holes N` sets how many holes the merged ring polygon
  must have (default 1), and `--enclose <boxes>` instead asserts that each box
  lies inside a hole of some ring, reporting the matched ring in a new
  `enclosures` array. The JSON changes are additive (`holes`, `enclosures`, and
  the `missing_holes` / `not_enclosed` violation kinds); verdicts and exit
  codes without the new flags are unchanged.
