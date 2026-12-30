- **`klt sim` reports how each loaded OSDI model was built** (#12279): an
  optional `<object>.osdi.build.json` manifest beside an object (Verilog-A
  revision or input digests, compiler version and build identity, target,
  flags, PDK store bundle) is reported as a `build` block next to the
  object's `sha256` -- in `environment.osdi_preload[]`, in
  `environment.remote.runner_osdi_preload[]` (and each `fleet[]` member), and
  in `environment.osdi_preload_runner_resolved[]`. The manifest is bound to
  the object's digest, and missing, malformed, stale or unreported metadata is
  `{"status": "unavailable", "reason": ...}`. With
  `options.stage_model_inputs`, only the documented fields (or the reason a
  manifest was refused) are staged, under the object's staged name and listed in `environment.staged_model_inputs` with
  `kind: "osdi_manifest"`. Additive; runs without a manifest behave as before.
  See `docs/cli/sim.md`, "OSDI build manifests".
