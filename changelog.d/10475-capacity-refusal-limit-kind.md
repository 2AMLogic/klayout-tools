- `klt sim` batch launch refusals now name the submitted image profile and the
  limiting resource. Spot refusals summarize the reported per-pool error codes.
  JSON errors expose `image_profile`, `limit` and `pool_error_counts`.
  `--list-jobs` labels remaining fleet budgets and explains why a job with
  budget headroom can still be refused. (#10475)
