- **`klt gen spiral_inductor`: a single-ended planar spiral inductor** (#10068,
  first child of #10064). A constant-width square or octagonal winding on the
  PDK's top metal runs from the `PLUS` terminal inward; its inner end lands on
  a multi-cut via (the deck's own fixed cut size, spacing and enclosure rules,
  as many cuts as fit) to a `MINUS` underpass one metal below, which leaves
  straight down under the winding. The winding is one closed outline with
  every vertex on the manufacturing grid and every edge on a multiple of 45
  degrees, which `klt mom` with `compute_inductance: true` reads as one
  constant-width trace. The response's additive `inductor` object reports the
  centreline length, metal areas, via landing, the modified-Wheeler inductance
  (Mohan et al., *IEEE JSSC* 34(10), 1999) and a sheet-resistance estimate
  read from the install's tech LEFs, each with its assumptions.
  `recognition_marker: true` draws sg13g2's `inductor2` marker, pins and
  device text from the deck, and `klt extract` then extracts the winding as a
  two-terminal `inductor`. DRC-clean under the curated `sky130`, `gf180mcu`,
  `sg13g2` and `sg13cmos5l` decks in both shapes. See
  `docs/cli/gen.md`.
