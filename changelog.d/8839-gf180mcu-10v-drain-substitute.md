- **`klt gen --pdk-pcell` writes a CO.4-clean substitute for gf180mcu's
  `nfet_10v0_asym` / `pfet_10v0_asym`** (#8839). The PDK's stock PCells draw the
  centre drain COMP exactly one contact wide, so every drain contact fails CO.4
  (16 markers at W = 4 µm, 212 at W = 50 µm, under the curated and the native
  deck alike). klt now applies upstream fd_pr#59's drain widening after the
  PDK's own routine draws — only while the resolved PDK lacks the fix, detected
  from the drawn drain COMP rather than a version string — and the report names
  which source it used in a new additive `pdk_pcell.source` /
  `pdk_pcell.substitute` provenance block. The same routines are importable
  with the PDK's own signatures from `klayout_tools.gf180mcu_ldmos`, so a
  generator importing `klayout_api_cells.draw_fet` switches in one line.
