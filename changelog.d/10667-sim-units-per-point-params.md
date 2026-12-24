- **`klt sim`: a `corners.units` record can carry its own `params`** (#10667).
  Each record now accepts a map of top-level `.param` names to numbers, so a
  request can run every point with its own value (a trip voltage or bias code
  measured there) without crossing `corners.params` rows and excluding the
  unwanted ones. Name and value rules, the `corner_id` suffix, the echoed
  `params`, the `engine: "xyce"` refusal and the runner checks are those of
  `corners.params`. Units without `params` keep their IDs and reports.
  `corners.units` next to a non-empty top-level `corners.params`, or next to
  `corners.temperature_param`, is now a `SimError`: both used to be ignored,
  so every unit ran the netlist default.
