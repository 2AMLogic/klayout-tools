- **`klt lvs --check`: a hashed include recorded `scope: "external"` is
  `unverifiable`, no longer `skipped`** (#8547): `environment
  .layout_netlist_closure` records an include outside the report's git
  repository with a hash but no path (a host path never lands in committed
  evidence), and `--check` used to list it under `skipped` and leave
  `status` to the checks that ran -- so a report whose request, reference,
  top netlist and mid include sat in a repository but whose leaf include sat
  outside it still answered `match` (exit 0) after that leaf was edited. The
  entry is now a `checks[]` result with `actual: null`, `match: false`,
  `status: "unverifiable"` and a `reason`, the same treatment as any other
  recorded digest whose input cannot be read on this checkout, so the report
  is `unverifiable` (exit 4) unless another check drifted it (a known edit
  keeps exit 3, with both entries visible). Consequence: such a report now
  exits 4 under plain `--check` even when untouched; re-anchor the walk with
  `--layout <netlist>`, plus `--reference <ref>` when the top-level inputs
  are outside the repository too. Includes recorded unhashed (a `$VAR` or
  `$PDK_ROOT` target) and a recorded `layout_netlist_closure_error` stay
  under `skipped` with `status` unchanged: no hash was ever recorded for
  them. `klt sim --check` is unchanged. Existing status value, no
  `schema_version` bump. See `docs/cli/lvs.md` "--check".
