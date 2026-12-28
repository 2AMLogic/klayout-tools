- **`klt sta` reports how many pins actually had an electrical limit**
  (#11278; additive -- **no** `schema_version` bump). `electrical_checks`'s
  four classes answered `coverage: "checked"`, `violation_count: 0` alike for
  a clean design and for a Liberty that declares no limit of that class
  anywhere (sky130 declares no `min_period`); a consumer could not tell "all
  pins within their limit" from "nothing to compare against" without parsing
  the Liberty itself. Each class now also carries `limit_census` -- counted
  inside the session from the engine's own report of every check of the
  class, never from the Liberty text: `count_unit` (`pins`, or `checks` for
  `min_pulse_width`), `population`, `limited_count`, `unlimited_count`,
  `unlimited_sample` (first 5) and `skipped_count`, with
  `limited + unlimited + skipped == population`. The population is the one
  OpenSTA evaluates (verified on `26Q3-1510-g6cb3f2b704`): every instance
  pin and port for the maximum-limit classes, less the ideal-clock fanout
  and, for `max_capacitance`, the non-drivers and constant drivers the engine
  leaves out (`skipped_count`, so those pins are never reported as
  compared); the `low` and `high` edge of each clock end a clock reaches for
  `min_pulse_width`; those clock ends for `min_period`. A class
  with no limit anywhere now reads `limited_count: 0`. The census is read
  from its own marker block, so when it cannot run or be read every member
  but `count_unit` is `null` -- never `0` -- and `coverage`, the violator
  counts and the worst-pin fields are exactly what they were. Works in `def`
  and `verilog` mode, per corner. New module
  `post_route_sta_limit_census.py` keeps `post_route_sta_electrical.py`
  under the file-size ceiling. See
  [`docs/cli/sta.md`](docs/cli/sta.md) "Limit census".
