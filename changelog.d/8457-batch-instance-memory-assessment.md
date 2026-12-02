- **`klt sim --backend batch` assesses a declared memory footprint before any
  S3 write** (#8457). With `options.mem_per_worker_mb` set, the client asks
  the fleet which instance types a launch would be admitted to request (2am's
  read-only `batch-fleet-provision.sh admission`, 2am#9011), looks each one's
  installed memory up with one `aws ec2 describe-instance-types` call, and
  compares both with `options.max_workers × mem_per_worker_mb` (one worker
  when `max_workers` is unset). A demand no admitted type holds is refused
  under `batch.job_ceiling_check: "enforce"` with
  `error.code: "batch_instance_memory_exceeded"` and warned under `"warn"`
  and `"split"`; a demand that fits only some types is warned in every mode,
  never refused. The assessment rides `environment.remote.job_ceiling` as a
  nested `instance_memory` object; a read that cannot be made records
  `assessed: false` and submits on one notice. Without the option nothing is
  asked of the fleet.
