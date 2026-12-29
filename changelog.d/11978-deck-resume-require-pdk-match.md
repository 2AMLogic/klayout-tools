- **`klt sim --resume` works with `--require-pdk-match` for batch deck lists** (#11978).
  A collected `unit.json` now records the worker's PDK stamp as `worker_pdk`; a gated
  resume reuses a unit only when that stamp passes the check, and runs it again
  otherwise. Units collected by an earlier `klt` carry no stamp, so they run again.
