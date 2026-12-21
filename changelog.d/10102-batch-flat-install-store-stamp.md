- **`klt sim --backend batch`: a worker whose PDK install is flat now reports
  its release stamp** (#10102, additive -- no existing field changes): when
  `$PDK_ROOT/<variant>/SOURCES` is unreadable (or `$PDK_ROOT` is unset), the
  worker's `stamp_*` fallback now reads the `.pdk-store.json` marker by the
  same nearest-marker rule as its `install` evidence -- inside the variant
  tree the worker resolved, then beside its real path, and a nearer marker
  that is present but unusable is not skipped. Before, the fallback read only
  the parent of `$PDK_ROOT/<variant>`, which in a flat layout is one level too
  high, so `pdk.stamp_*` stayed `null` and `pdk_stamp_comparison` could never
  reach `match` for such a worker although `install.version` was reported.
  `stamp_scheme` is `store-version-sha256`, `stamp_sha256` the SHA-256 of the
  full trimmed version (hashed before the display bounds on `stamp_text` and
  `install.version`), and `stamp_text` `store:<version>`. The `SOURCES` probe
  and its precedence are unchanged, as is the fallback to `$PDK_ROOT/<variant>`
  for a nested bundle link with no discoverable variant tree (#5318). The
  stamp now follows the tree the worker resolves, so a `$PDK_ROOT` that holds
  no install of the requested variant no longer lends another PDK's marker.
