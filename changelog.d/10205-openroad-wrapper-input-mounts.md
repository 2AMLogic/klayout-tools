- **The installed `openroad` Docker wrapper mounts request-supplied inputs
  that lie outside the working directory** (issue #10205; additive -- a new
  `KLT_OPENROAD_INPUT_DIRS` launch variable and an optional
  `engine_logs[].env_overrides` key, no `schema_version` bump). `klt
  place-and-route` resolves `macros[].lef` and `macros[].lib` relative to the
  request file and writes their absolute paths into the Tcl it hands
  `openroad`, so with `cd work/route && klt place-and-route request.json` a
  macro LEF in `../views/` was readable by `klt` and outside every mount of
  the wrapper `scripts/install-openroad-docker.sh` writes, and the first
  stage failed with `[ERROR ORD-0001] <path> does not exist.` -- true inside
  the container, false on the host, with nothing naming a mount gap. Every
  OpenROAD launch now sets `KLT_OPENROAD_INPUT_DIRS` to the newline-separated
  directories of the host files its own script reads, read back from the
  script's `read_liberty`/`read_lef`/`read_verilog`/`read_def`/`read_spef`
  lines (the stages, the global-route detour retry, the corner sweep, the
  SPEF timing session, and `klt sta` alike, including its `request.spef`
  and the per-corner map form), and a wrapper generated from the current
  installer mounts each one not already under `$PWD`, `$PDK_ROOT`,
  `$TMPDIR`, `/tmp` or the klt cache root read-only at the identical path,
  so the paths in the Tcl resolve unchanged. A directory already under one
  of those mounts keeps that mount's access mode, the filesystem root is
  never mounted, and a directory that does not exist is ignored rather than
  created by Docker. A symbolic link anywhere in
  an input's path, the file itself or a directory above it, also lists each
  directory the link chain leads through (`views/blk.lef -> ../real/blk.lef`
  lists `real` too, and `route/views -> ../views` lists `views`), since the
  container resolves each hop with only its own mounts; and a directory whose
  name contains a newline is never listed -- the variable cannot represent
  it, and split at the newline its tail would name some other directory for
  the wrapper to mount -- so that run fails as it did before this change.
  Generated Tcl now also escapes a vertical tab or form feed in a path or
  name, which Tcl would otherwise split into two words.
  The same request therefore runs from `work/route` and
  from `work`; native OpenROAD is unaffected. `macros[].gds` is not listed
  (the DEF->GDS merge reads it on the host), nor are `read_db` checkpoints
  (their invocation writes beside them), and outputs must still stay under
  `$PWD` or `$TMPDIR`. The mount-namespace hint on an engine
  error now also names the installer, since a wrapper generated before this
  change ignores the variable: its users keep the common-ancestor
  workaround (`cd work && klt place-and-route route/request.json`) or
  regenerate the wrapper. The variable is read by the wrapper and never
  forwarded into the container. See `docs/cli/place-and-route.md`,
  "Installing OpenROAD".
