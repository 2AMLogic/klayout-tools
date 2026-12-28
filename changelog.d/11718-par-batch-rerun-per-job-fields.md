- **`klt place-and-route --check --rerun` can reproduce a batch report**
  (#11718). Per-job values (`job_id`, `elapsed_seconds`), fleet placement
  (`region`, `instance_type`, `lifecycle`, `spot`) and the submitting client's
  version no longer read as drift, in `environment.remote`, its `fleet[]`
  entries or `corner_runs[]`. `klt evidence canonicalize --kind
  place-and-route` drops the same fields. Runner version and compatibility are
  still compared.
