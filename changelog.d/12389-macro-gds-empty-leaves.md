- **`klt place-and-route` accepts defined empty leaves in a hard macro's GDS**
  (#12389). An empty cell that a `macros[].gds` view explicitly defines below
  its master no longer fails the DEF/GDS merge as unmatched. Unresolved
  references still fail. The check is also stricter: a master shared by several
  placements must be drawn when any of them declares `gds`, and a master the
  DEF places directly must not consist only of empty cells. Every declared
  `macros[].gds` file must define its master itself, so neither another file
  nor a same-named cell in the standard-cell GDS fills an empty one. A macro's
  private cell no longer draws into a standard cell's explicitly empty child,
  and a generated `<name>$<n>` alias no longer satisfies another view's
  unresolved reference of that name.
