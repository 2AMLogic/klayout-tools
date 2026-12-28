- **`klt functional-verification` names a cross-variant PDK tree in
  `provenance.pdk.linked_trees`** (#9600): when the resolved gate-level cell
  models live in a different PDK variant tree than `provenance.pdk.name` (a
  cross-variant symlink), the report now carries the shared `[{name, version}]`
  field `klt sim` emits, so a consumer pinning a PDK revision is not told the
  named variant's stamp when the bytes came from elsewhere. It is path-free and
  absent when the models sit in the named variant's own tree. `provenance.deck`
  stays `null`: the first resolved model file reaches only the PDK block, and no
  deck name is passed. Additive; no `schema_version` bump.
