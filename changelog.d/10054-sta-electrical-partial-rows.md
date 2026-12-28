- **`klt sta` rejects torn maximum-limit violator rows and reports what it
  could still read** (#10054; additive — **no** `schema_version` bump). The
  `max_transition` / `max_capacitance` reader took the pin of a
  `report_check_types` row as "everything left of the last three numbers", so
  on a corner with thousands of max-slew violators a row with a duplicated
  column (`u_x/_09491_/DE 1.50000 2.47396 -0.97396 -0.97396 (VIOLATED)`) or a
  spliced pin fragment was accepted with the surplus inside `worst_pin`, and
  three of the six rows quoted in the issue read as `coverage: "checked"`
  with a false pin. A row is now readable only as exactly `<pin> <limit>
  <value> <slack> (VIOLATED)` -- one whitespace-free pin and three decimal or
  scientific numbers, as OpenSTA prints it (bus bits unescaped, `u0/Y[3]`, on
  `26Q3-1510-g6cb3f2b704`); anything else leaves the class `"unsupported"`
  with null counts, as before. Such a class additionally carries
  `observed_marked_row_count` (readable plus unparsed marked rows, net rows
  excluded -- not a count of violating pins) and `readable_worst_excess` /
  `readable_worst_pin` (the worst row that did parse, `null` when none did):
  partial observations of a damaged table, never its true count or its global
  worst violator. The two minimum-limit classes, every `checked` / `not_run`
  class and a rejected command are unchanged. See
  [`docs/cli/sta.md`](docs/cli/sta.md) "Electrical limit checks".
