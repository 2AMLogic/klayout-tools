- **`klt sim` batch reports: one rule reads the job records of either
  shape** (#11403, documentation and a helper — no report key changes). An
  unsplit `batch` report's `environment.remote` *is* the job record; a split
  one's (`remote.hosts > 1`, `batch.max_units_per_job`,
  `batch.job_ceiling_check: "split"`) is a run-level object whose records are
  its `fleet[]` entries. A verifier that read `fleet[]` alone found no job in
  an unsplit report, so it verified nothing, silently. Both shapes are now
  named in `docs/cli/sim.md` ("Reading the job records") with one reading
  rule — `fleet` where it is a list (`null` slots kept), else the block
  itself where it carries a `job_id`, else no records — available as
  `klayout_tools.sim_batch_fleet_rollups.job_records`. Zero records, a
  `null` slot or a record without `netlist_closure_verified_by` each mean
  *not verified*, never *passed*; the key vouches for the staged inputs only,
  not for an include the worker reads for itself. Report bytes are unchanged.
