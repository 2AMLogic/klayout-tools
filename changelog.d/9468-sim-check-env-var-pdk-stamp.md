- **`klt sim --check` accepts a literal `$PDK_ROOT/` include on a worker's PDK
  stamp** (#9468): an `environment.netlist_closure` entry with
  `unhashed_reason: "env_var"` whose `target` is `$PDK_ROOT/<relative>` or
  `${PDK_ROOT}/<relative>`, with `<relative>` staying inside the root (a
  `..` that walks back out, the bare root, or a second `$` in `<relative>` is
  not accepted), no longer forces `indeterminate` when the report carries the
  worker's own stamp (`environment.remote.worker_environment.pdk.stamp_sha256`,
  or every `fleet[]` member under sharding, each `capture: "ok"` and all
  carrying one value, #9474). It is
  accepted the way a `pdk_root` entry is (#9462) — additive `accepted_by:
  "pdk_stamp"` on the `skipped[]` row, top-level `pdk_stamp` and `note` — and
  only on that worker-observed stamp: the executing host expands `$PDK_ROOT`
  itself, so the submitter's `provenance.pdk` describes the wrong tree and
  never accepts it. With no worker stamp the entry stays `indeterminate`, as
  does every other `$VAR` target (`$HOME/...`, `$PDK_ROOTX/...`). No field is
  renamed or removed.
