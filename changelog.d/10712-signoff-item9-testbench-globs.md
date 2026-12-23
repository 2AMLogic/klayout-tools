- **`klt signoff --attest 9` accepts `{"glob": "<pattern>"}` members in
  `testbenches`** (#10712): the glob form items 1 and 10 already take now works
  for item 9, so an inventory can cover every bench file under a directory. A
  bench added later that matches the glob is drift under `--check` once it is
  tracked, instead of leaving the item `met` with the bench missing from the
  inventory. Globbed benches run under the top-level `cold_start`; an inventory
  without one is refused, naming the matches that have none. The existing glob
  rules apply (git-tracked files only, inventory `schema_version` 2, no zero
  matches, no overlap with a listed path). **Additive**: existing inventories
  attest byte-identically. Documented in
  [`docs/cli/signoff.md`](docs/cli/signoff.md) "Glob members".
