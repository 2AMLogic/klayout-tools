- **`klt sim` requests can require a batch runner that reports the model
  library closure** (#12406). Set
  `options.require_model_library_closure: true` (default `false`; requests
  without it are unchanged). A published batch image older than `klt` 0.10.17
  is refused with `batch_runner_feature_unsupported` before anything is
  uploaded or launched, also under `runner_version_check: "warn"` and on
  `--dry-run`; a worker that cannot be judged from the image pointer (unknown
  version, or a development build on 0.10.17) is probed by the job's preflight
  and exits 87 before simulating. This requires the runner's capability, not an
  `observed` result: check `runner_model_library_closure_status` per job. A
  deck list, command list, Xyce or SSH `remote` request with the option is
  refused, since those never observe a closure.
