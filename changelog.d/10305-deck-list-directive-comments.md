- **Fixed** (#10305). In `klt sim` deck-list requests, a trailing comment
  on `.include`, `.inc` or `.lib <file> <section>` now stays out of the
  file path. For example, `.include x.inc $ models` stages `x.inc` and
  `.lib $PDK_ROOT/x.lib tt ; corner` puts only `$PDK_ROOT/x.lib` in
  `host_resolved`. A `.lib` followed only by a comment reports zero
  arguments. A commented `.lib <section>` definition reports the section
  name and asks for the comment on a separate line.
