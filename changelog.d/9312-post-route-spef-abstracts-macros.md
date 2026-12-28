- **`klt place-and-route` with `post_route_spef: true` abstracts every `request.macros` entry in its own extraction** (#9312, 2026-12-07).
  The `klt extract --parasitics` pass behind `spef_sta` now hands each macro's master
  name to `--abstract-cells` and its `macros[].lef` to `--abstract-cell-lef`, so a hard
  macro's GDS hierarchy is never searched for devices and everything else is extracted
  flat as before. The pass previously had no way to skip a macro's interior at all. The
  macro's pins still reach the written SPEF's `*CONN` entries through the routed DEF's
  own `NETS` section, and the top-level nets keep their `*D_NET` blocks. With no
  `request.macros` the extraction call is unchanged, and a macro whose pins resolve from
  neither its LEF `PORT` boxes nor labels on its own GDS cell is left flat as before
  rather than failing the pass. Standard cells are
  not abstracted and the macro's own routing metal stays in the layout, so abstracting the
  macro alone does not make the pass quick: 44 min on a 120-cell top with one 1 kB sky130
  SRAM, measured live on the tree carrying this change (#9324).
