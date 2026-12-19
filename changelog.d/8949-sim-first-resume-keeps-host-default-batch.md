- **`klt sim --resume` on a first run no longer steps an environment-selected
  `batch` backend back to `local`**
  (issue #8949, behavior fix — `klt sim` `schema_version` unchanged, no JSON
  field added): under `KLT_SIM_BACKEND=batch` with no `--backend` flag and
  no `request.backend`, `--resume` stepped the host default back to `local`
  before it looked at `-o`, including when the output directory held nothing
  to resume at all. A first run of a multi-unit grid — `klt sim request.json
  --resume --wait-for-capacity 600 -o <empty dir>` — exited 1 with
  `--wait-for-capacity requires backend 'batch' (got 'local')`, and the same
  command without that flag ran the whole grid on the submitting host. A
  resume whose output directory holds neither a `checkpoint.json` nor
  retained batch state is now a fresh dispatch: the backend resolves as for
  the same request without `--resume`, so the grid goes to the fleet with or
  without `--wait-for-capacity`, whether resume comes from the flag or from
  `options.resume`, and `environment.backend` records
  `{"resolved": "batch", "source": "env", "requested": "batch"}`. Resume
  stays live on that first run, so an interruption is continued from the same
  directory. A resume over a local `checkpoint.json` alone still runs
  locally, a fresh single-unit request still keeps its local fallback, and an
  explicit `--backend` is never overridden.
