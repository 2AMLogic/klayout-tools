- **The first OpenROAD `invocation.json` snapshot is published atomically**
  (#8565). The launch-time record under `openroad-logs/<id>/` is written to a
  temp file and linked into place, so a concurrent reader finds it absent or
  complete, never empty. A pre-existing record is still preserved and reported
  in `retention_errors`.
