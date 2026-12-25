- **`klt sim` `measurements[].tian` offers `unity_crossing_count` and the
  all-crossing margin tokens `phase_margin_min_deg`, `gain_margin_min_db` and
  `encirclement_count`** (#11163), for both the `tv`/`ti` and
  `series_injection` forms. They are reduced from the same `T` vector as the
  other `tian` metrics and graded as their `transfer` namesakes are. A sweep
  with no 0 dB crossing counts `0` instead of having to be inferred from
  diagnostics; the three margin entries' `tian` member also carries `margins`
  and `verdict`.
