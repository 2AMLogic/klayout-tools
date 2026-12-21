- **`klt gen spiral_inductor`: symmetric centre-tapped winding**
  (`topology: "symmetric_ct"`, `"differential"` accepted; #10069, second
  child of #10064). Two mirror-image square or octagonal half-windings on the
  top metal are joined at the centre through an underpass bridge with
  multi-cut via landings; `PLUS` and `MINUS` leave on the metal below, `CT`
  down a channel between the halves on the winding metal, so the two
  terminal-to-tap paths are the same length. `turns` counts quarter turns per
  half-winding. The `inductor` object reports the paths, landings and areas,
  a modified-Wheeler estimate for the series winding and for one half (mutual
  coupling between the halves deliberately not modelled), sheet resistance per
  metal, and -- since the winding is three polygons on one metal -- `klt mom`'s
  range per winding-metal segment. `recognition_marker: true` now also draws
  sg13g2's `inductor3` marker, `LA`/`LB`/`LC` pins and device text from the
  deck, and `klt extract` extracts the winding as a four-terminal `inductor3`.
  The single-ended winding stays the default and unchanged. DRC-clean under
  the curated `sky130`, `gf180mcu`, `sg13g2` and `sg13cmos5l` decks in both
  shapes. See `docs/cli/gen.md`.
