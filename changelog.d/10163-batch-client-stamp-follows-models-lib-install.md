- **The batch client PDK stamp now describes the install `models.lib` resolved
  under** (#10163). `$PDK_ROOT` was a hard pin for the client stamp but only the
  first search candidate for a PDK-relative `models.lib`, so a flat `$PDK_ROOT`
  that discovery does not take for `models.pdk` (no descriptor, directory not
  named for the variant) was stamped while the model library came silently
  from a later install: `pdk_stamp_comparison` could grade one open_pdks
  revision while the client had read another's models. The stamp is now read
  from the install the PDK search order selects, with `$PDK_ROOT` as its first
  candidate; `$PDK_ROOT` is read directly only when the search selects none.
  A nested `$PDK_ROOT/<variant>` and a flat root named for the variant are
  selected for both reads as before.
