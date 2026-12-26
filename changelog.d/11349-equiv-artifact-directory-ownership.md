- **`klt equiv` runs that share a request directory no longer overwrite each
  other's proof artifacts** (#11349). Every stage script, netlist, log,
  replay testbench and `--resume` record has a fixed name under `.klt/equiv/`,
  so two invocations in one directory used to interleave: Yosys executed
  whichever script was on disk when it opened it, and a broken pair could be
  reported `"equivalent"` while the report still named its own inputs. A run
  now owns that directory for its whole lifetime through the shared
  output-directory lock (#2770). A concurrent invocation waits for it -- up to
  10 minutes -- and then runs exactly as an isolated one, so each request gets
  its own verdict; past the wait the run fails with `error.code:
  "outdir_locked"` (retry once the owner has finished). A `--resume` run
  reads, validates and commits its stage record under the same ownership, so
  it never validates a record against artifacts another request's run is
  writing. `--check` without `--rerun` takes no lock.
