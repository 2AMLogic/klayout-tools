- **`klt liberty check FILE... [--lef MACRO.lef] [--format {text,json}]` validates standalone Liberty (`.lib`) files offline** (#9384).
  Everything else in `klt` that touches a Liberty file needs more than the file -- `klt sta` a
  placed design and a PDK, `klt synthesize` / `klt techmap` a netlist to map, and `klt
  characterize` writes one rather than reads -- so a repo that generates a Liberty view had
  nothing to check it with. The
  new verb reads each file with the shared reader in a new opt-in strict mode, which refuses an
  unclosed group, a missing `;` after either attribute form and a repeated singleton attribute
  within a group (repeated `timing()` groups stay distinct, and the attributes Liberty lets repeat
  -- `voltage_map`, `define`, `power_rail`, `pin_opposite` and the rest of a listed set -- keep
  every value), and walks the group tree: the library name
  against the file stem, units and `nom_*` as declared, operating conditions, each cell's pins
  and expanded bus bits, and every `timing()` group (including a bus bit's arcs under the
  bus's member `pin` groups) with its type, related pin, `when` and tables. Timing tables reject non-numeric and non-finite entries and a `values` shape that does
  not match `index_1 x index_2`, using the table's own indices and its template's as defaults;
  an unresolved template or dimension is a finding when needed to check the shape. With `--lef`,
  each LEF `MACRO` selects the Liberty cell of the same name and the two pin sets (including
  `pg_pin` names and bus bits) are compared, Liberty-only and LEF-only separately -- the
  ORD-2001 / ORD-2002 mismatch OpenROAD reports only on a linked design. A file that cannot be
  read or parsed gets a per-file finding and never suppresses the other files. The command exits
  0 when the report is clean and 1 when it has a finding; `--format json` emits one
  deterministic `schema_version: 1` report on stdout on pass and on fail, so the verdict can be
  committed as evidence and re-checked later. The reader's default mode is unchanged for its
  existing callers.
