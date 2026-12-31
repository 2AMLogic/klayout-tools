- **A `klt sim` deck list can reduce large outputs on the worker** (#12336).
  A `decks[]` entry's new `reduce` object runs an operator-approved, staged
  command beside the deck once ngspice succeeds, and returns only the declared
  results, the streams and `unit.json`. The intermediate rawfile is not uploaded
  or downloaded. Approval uses `--command-approvals` /
  `$KLT_SIM_COMMAND_APPROVALS` with a content-hash binding, and a `batch` runner
  without the capability is refused instead of skipping the reduction.
