- **`klt place-and-route` can extract its post-route SPEF with OpenRCX**
  (#12654). `post_route_spef_engine: "openrcx"` runs the `post_route_spef` pass
  on the routed DEF with the PDK's rules file instead of `klt extract
  --parasitics` on the merged GDS; the timing session and `post_route_sdf` are
  unchanged. The rules file comes from the PDK variant and
  `pdk.interconnect_corner`, or from `post_route_spef_rules`. `spef_sta` records
  the engine, the rules file and its SHA-256, which `--check --rerun` compares.
  `--resume` switches engine or rules without routing again. The default is
  unchanged.
