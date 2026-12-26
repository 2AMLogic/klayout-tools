- **`klt sim` runs its paid Batch fleet launches one at a time after a
  shared vCPU budget refusal** (issue #11274; behaviour only -- no new flag,
  request field, `schema_version` bump or change to refusal codes and
  `capacity_wait` report fields). Every `launch --apply` takes a reservation
  of the fleet's largest configured instance type before the provisioner
  reads the inventory, and every other launch counts that hold. So the
  members of a `--batch-set`, or the shards of one request, each waiting out
  a refusal on its own thread, refused one another while vCPU sat unused.
  Once any launch in one `klt` process is refused with
  `limit: shared_vcpu_budget`, the later `launch --apply` calls of that
  process run one at a time until one succeeds; that opens the gate again
  and launches run concurrently as before. Any other refusal
  (`spot_pools`, `instance_cap`, `profile_vcpu_slice`, `unidentified`) or
  other failure leaves the gate as it was. The gate is held around the
  launch command only, never around a backoff sleep or a status poll, so a
  queued launch holds no reservation and does not delay another member's
  wait; no `launching` phase is reported for a launch still queued, and each
  second it is admitted again, so a member the set closed (`not_launched`)
  or a client that was interrupted leaves the queue without launching. A
  launch command that fails, times out or is interrupted releases the gate.
  The gate is per process and does not order launches across `klt` processes
  or hosts (the fleet's own admission). See `docs/cli/sim.md`, "Capacity
  refusal and `batch_no_capacity`".
