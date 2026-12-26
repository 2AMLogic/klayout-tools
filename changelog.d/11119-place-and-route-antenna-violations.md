- **`klt place-and-route` names the pins that violate antenna rules** (#11119).
  Beside `antenna_violation_count`, a route-stage response now carries
  `antenna_violations` (net, instance, pin, layer, ratio check, ratio and
  limit after antenna repair; worst first, at most 100),
  `antenna_violation_entry_count` (the untruncated total) and
  `antenna_report_path` (the full `check_antennas` report, written into the
  output directory and collected back with `--backend batch`). A clean route
  reports `[]`; a report that cannot be read or parsed reports `null`.
  Additive: no `schema_version` bump.
