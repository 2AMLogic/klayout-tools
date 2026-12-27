- **`klt synthesize --check` reports an absent netlist as `unverifiable`
  (exit 4), no longer as `drifted` (exit 3)** (#10946). The gate-level netlist
  is run output, so a fresh clone that holds the committed report has none.
  Cheap mode used to re-hash a file that was not there and report the
  resulting `actual: null` on `netlist_sha256` like a hash that had moved,
  although every provenance hash matched. When the report records a
  `netlist_sha256` and the netlist cannot be read — missing,
  `scope: "external"`/`"absent"`, or a `--netlist FILE` naming no file — that
  `checks[]` entry now carries `status: "unverifiable"` and a `reason` naming
  the file that was looked for, or the path that cannot be resolved, and how
  to supply it; text output marks it `[UNVERIFIABLE]` and prints the reason.
  If another check drifted the report is still `drifted` (exit 3), and a
  netlist that is present and differs stays `drifted` too. **This changes the
  public exit code for that one case from 3 to 4**: a gate that reads only the
  exit code gets `4`, never `0`, for a report whose netlist was deleted or
  never written. A report with no recorded `netlist_sha256` (a legacy report,
  or an `abc_timeout` partial) keeps `drifted`. `--skip-deck` reports the
  same verdict together with its `skipped` list, `--rerun` is unchanged, and
  so are other verbs' `--check` results. Supply the netlist with a plain
  `klt synthesize` run or `--netlist FILE`; `--rerun` writes to a scratch
  directory and leaves nothing at `netlist_path`.
