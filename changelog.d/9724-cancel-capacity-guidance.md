- `klt sim --cancel` no longer tells a caller to terminate instances the fleet
  could not stop. When `unterminated_instances` is present, text output says the
  job's cancellation record is written while its capacity is not released — the
  instance keeps counting against the shared vCPU budget until it leaves the
  fleet's active inventory, with no reliable estimate for when — prints the
  same-fleet `--list-jobs` command, and hands the job ID, instance IDs, fleet
  profile and region to a fleet captain or administrator for an authorized
  cancel (#9724).
