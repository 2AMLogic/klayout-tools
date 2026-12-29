- **`klt netlist --backend batch` forwards the runner's `warnings`** (#10788).
  The client rebuilt its payload from the runner's `report.json` and copied
  `pdk`, `block`, `xschem`, `status` and `netlist`, but never `warnings`, so
  every warning the runner's `klt` computed stayed on the runner: the client
  reported `status: generated` with no `warnings`, and the text format printed
  no warning line either. A runner `klt` that carries #10785 now reaches the
  caller under `--backend batch` too: the `include_not_opened` entry, and the
  `split_netlists_omitted` entry, appear unchanged in the client's payload in
  generate mode and in `--check` mode, each with its `klt netlist: warning:`
  line on stderr. With no `warnings` list in the runner's report the payload
  has no `warnings` key, as before. The entries keep the runner's text, so an
  `include_not_opened` `file` may name a path on the runner. `status`, the
  exit code and the netlist bytes are unchanged. See `docs/cli/netlist.md`,
  "An include xschem could not open is a warning, not a failure".
