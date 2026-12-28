- **`klt place-and-route` now fails a `macros[].lib` corner mismatch before
  any stage runs** (#9346; no `schema_version` change, no field added or
  removed, generated stage and sweep Tcl unchanged). Since #9340 the
  post-route corner sweep reads every `macros[].lib` at each swept corner,
  and a `lib` with no entry for a swept corner and no `"default"` is a hard
  error — but it was raised only once the `route` stage had written its
  checkpoint, after `floorplan`/`place`/`cts`/`route` had already run for
  minutes. Because the `--resume` stage hash digests the whole request,
  fixing the request then invalidated every committed stage and the whole
  flow ran again from scratch. The swept corner set is now resolved, and
  every macro's liberty validated for it, alongside the nominal-corner
  (`pdk.corner`) resolution and before the stage loop. The same error
  (naming the macro, the corner and the available keys) now fires with no
  stage script written or handed to the engine. **Behaviour change:** the
  check is not scoped to `target_stage: "route"` — a request whose sweep
  would hit the mismatch, or whose `pdk.sweep_corners` names a corner the
  library does not ship, now fails at request validation for any
  `target_stage`. `target_stage` is excluded from the resume hash, so a
  pre-`route` `--resume` commit would be invalidated by the later fix all
  the same; failing at the first run keeps those commits valid. To migrate,
  add the corner's macro liberty, key one entry `"default"`, or scope
  `pdk.sweep_corners` to the corners the macro is keyed for (`[]` sweeps
  nothing).
