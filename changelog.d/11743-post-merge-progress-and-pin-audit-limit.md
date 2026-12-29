- **`klt place-and-route` names the steps after the DEF→GDS merge, and the pin
  connectivity audit has a time limit** (#11743). The pin audit, well check,
  SPEF extraction, SPEF timing session and `write_sdf` are passes of
  `<top>_post_route_progress.json`, with `started`/`finished` lines and
  heartbeats on stderr. The audit stops after `request.pin_audit_timeout_s`
  (default 3600 s) and reports `unchecked` with a warning; its result also
  carries `elapsed_s`, `time_limit_s` and `workload`. A failed SPEF pass now
  carries `error.step` (`spef_extraction` or `spef_sta`), and its message
  gains the `post-route step '<step>' failed:` prefix.
