- **Vendor PCell availability documented per PDK family** (#8620, 2026-12-02):
  `docs/cli/gen.md` now has a note under the "PDK-family support" table saying
  which families' own PCell library `klt gen --pdk-pcell` can reach. sky130A
  is not reachable in a stock environment (missing `gdsfactory`/`kfactory`;
  fall back to `mos_array`/`res_array`), `gf180mcu` varies by install and by
  package, and `sg13g2` needs a provisioned install. It also states that
  `klt pdk pcell-check` exit `5` means at least one package failed to import,
  not that no vendor PCell loaded, and the Phase-1 scope table gains an
  open_pdks `gf180mcuD` row. Docs only; no CLI, JSON or exit-code change.
