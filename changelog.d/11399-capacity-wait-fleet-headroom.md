- **`klt sim --wait-for-capacity` brings a waiting Batch fleet launch forward
  when the fleet's shared vCPU headroom fits it** (issue #11399; behaviour
  only -- no new flag, request field, `schema_version` bump or change to
  refusal codes and `capacity_wait` report fields). The capacity wait retried
  a refused launch on a timer alone: about 30 s, doubling to 10 min, so a
  600 s budget made about five re-launches and a job asleep in a long backoff
  was seldom asking when the shared vCPU budget freed a reservation. After a
  refusal with `limit: shared_vcpu_budget` whose message names the hold its
  launch asked for (`+ 1 instance(s) of up to 32 vCPU exceeds
  BATCH_MAX_VCPU=...`), the client now reads `batch-fleet-provision.sh
  status --json` between the backoff's sleeps -- after 30 s, then every
  15 s -- and launches the same job as soon as a reading reports
  `vcpu_headroom` at least that hold (the figure `--list-jobs` prints). A
  reading takes no reservation and launches nothing; while it reports no
  room the launches come at the backoff's end as before. A reading is part
  of the backoff, not added to it (the status command is given only what is
  left of it, and `capacity_wait.waited_s` still counts sleep alone), so the
  wait still ends within its budget, and a client interrupted during a
  reading launches nothing afterwards. A null `vcpu_headroom`, a status command that fails, times out or
  is unsupported, and a refusal worded without the figures each leave the
  wait on the timer (a status failure never ends it); every other refusal
  (`spot_pools`, `instance_cap`, `profile_vcpu_slice`, `unidentified`)
  reads nothing. One reading serves every launch the process has waiting on
  that fleet and is spent at the rate of the holds it brings forward, so an
  opening launches one waiter; a launch brought forward and refused anyway
  is not made again sooner than the 30 s floor. See `docs/cli/sim.md`,
  "Capacity refusal and `batch_no_capacity`".
