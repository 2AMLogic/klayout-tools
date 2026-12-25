- **`klt sim --list-jobs` reports how much of the reserved vCPU is held by
  launches still waiting for admission** (#11055; additive -- two new nullable
  `fleet` fields, no `schema_version` bump). `fleet` gains `vcpus_waiting` and
  `waiting_launch_count`, the waiting launches' share of `vcpus_reserved` and
  `reservation_count`. Both are null when the provisioner omits them, sends
  null, or does not report `vcpus_reserved`, so an older provisioner still
  works. A negative or non-integer waiting figure, one larger than its total,
  or one reported without the other is `batch_fleet_status_unreadable`, like
  the other reservation fields. The text output states the split under the
  `Launch reservations:` line: the waiting launches' count and vCPU, then the
  other reservations' count and vCPU (admitted launches not yet in the
  inventory, as much as holds that outlived their job), or a line saying the
  provisioner did not report it. This releases no hold: a finished job's
  `request-` hold still needs an operator reconcile. See `docs/cli/sim.md`,
  "List jobs on the fleet".
