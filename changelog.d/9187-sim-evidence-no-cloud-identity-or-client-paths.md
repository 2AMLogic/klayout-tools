- **Breaking (field removal): `klt sim` evidence no longer records the cloud
  instance's identity, the availability zone, or paths on the submitting
  machine** (#9187, operator ruling 2026-12-06). Reports are committed to
  public repos as append-only evidence, so the fields that name one cloud
  run or one submitting machine stop being written. `environment.remote`
  (and each `fleet[]` member) no longer carries `instance_id`,
  `availability_zone` or `ami_id` — on the `remote` backend, where
  `RemoteLauncher.provision()` stops returning them, and on every batch
  verb that builds the block through `batch_environment` (`klt sim`, `klt
  netlist`, `klt drc`, `klt extract`, place-and-route, signoff-generator and
  the deck/command lists). `environment.client_ngspice_binary` is no longer
  written on an off-host `klt sim` report (`client_engine_build`, the
  submitter's build probe and digest, stays). The `--job-status` payload's
  `instance` block forwards `instance_id`, `availability_zone` and `ami_id`
  no longer and has no `instance` block at all when `status.json` carries
  none of its fields; its text rendering shows the region where it showed
  the zone. The `--dry-run` response's `published_runner.images[]` omits
  `ami_id`, and the pre-launch runner-version and engine-pin refusals and
  warnings name an image by PDK, region and runner version instead of its
  AMI id. What stays: `job_id`, `region`, `instance_type`, `lifecycle`,
  `spot`, `pdk_snapshot` and every provenance digest, all unchanged in
  value — removing the fields touches no hashed input. `--portable-paths`
  keeps its batch-set role (member report paths relative to the aggregate)
  and now finds no client binary path to omit. The fleet harness still
  publishes the fields in `status.json` and the AMI manifest is unchanged
  (inputs, not records); the live stderr progress line still names the
  instance. Reports committed before this change are left as written.
  `schema_version` is unchanged, as for the `bucket` removal (#3777).
