- `klt pex --device-only-leg` reports a failed device-only leg instead of
  silently reducing it to `null` fields (#10787). A third leg that raised is
  recorded in `backend_failure` with `side: "device-only"` (an extracted-side
  failure keeps precedence), `testbenches[].sides.device_only` carries the
  leg's evidence when it returned a report, lost device-only shards appear in
  `unfinished[]`, and one stderr line names the cause — for blocking and
  `--attach` runs alike. **Behaviour change:** the exit code is now `4`
  whenever a `delta[]` row that should carry a device-only value has
  `device_only_status: "error"`, even though the row's own `status` and the
  report's `status` are unchanged; such runs used to exit `0`.
