- **Stopping `klt sim` on the batch backend now stops its fleet launchers**
  (#11158). `batch-fleet-provision.sh launch` and its subshells outlived a
  terminated client and went on retrying admission against the shared fleet
  budget. On POSIX every launcher now runs under a supervisor that ends its
  whole process group (SIGTERM, 20 s for its exit handlers, then SIGKILL) when
  the client is signalled, dies (SIGKILL included) or times the launch out.
  A process a finished launcher left in its group is ended the same way.
  After SIGINT or SIGTERM `klt sim` starts no further launcher, names the job
  ids on stderr and reports `batch_client_interrupted`, the partial report of
  a sharded run or split deck list, or `set_interrupted` entries under
  `--batch-set`, for launches
  as well as for the status wait. The job itself is not cancelled: use
  `klt sim --cancel <job id>`.
