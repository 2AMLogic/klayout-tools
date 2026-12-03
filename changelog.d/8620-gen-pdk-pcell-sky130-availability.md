- **Vendor PCell availability documented per PDK family** (#8620, 2026-12-02):
  `docs/cli/gen.md` now has a note under the "PDK-family support" table saying
  which families' own PCell library `klt gen --pdk-pcell` can reach. sky130A
  is not reachable in a stock environment (missing `gdsfactory`/`kfactory`;
  fall back to `mos_array`/`res_array`), `gf180mcu` varies by install and by
  package, and `sg13g2` needs a provisioned install. Exit `5` from
  `klt pdk pcell-check` means the probe reported at least one unavailable
  package or library. Its JSON output gives the cause in `unavailable[].reason`
  and lists usable libraries in `libraries[]`. The Phase-1 scope table includes
  the open_pdks `gf180mcuD` partial-load example.
