- **`klt erc`, `klt extract` and `klt lvs` now explain why `--check --rerun`
  cannot resolve a repo-scoped input** (#12427). When a copied report sits
  outside every Git checkout, the exit-`1` error names the recorded input,
  the report and its directory, and suggests keeping the report in the
  checkout. Text output escapes control characters in those paths. JSON
  preserves the message. LVS names the unresolved side after applying
  `--layout` and `--reference` independently. Passing the original files in
  their checkout to Extract or LVS can produce a match without moving the
  report. Cheap checks and errors for missing fields are unchanged.
  See [ERC](docs/cli/erc.md), [Extract](docs/cli/extract.md) and
  [LVS](docs/cli/lvs.md).
