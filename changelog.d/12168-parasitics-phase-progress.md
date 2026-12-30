- **`parasitics_compute` heartbeats name the phase and how far it is**
  (#12168). On a large routed block the stage runs for tens of minutes. Its
  `still running` line now ends with the pass that is running and, where that
  pass walks a known list, a completed/total count (for example
  `-- phase vertical_coupling -- 2714/5515 net-levels`). This applies to
  `klt extract --parasitics` and to `klt place-and-route`'s
  `post_route_spef` extraction. Progress is stderr only; the response, the
  SPEF and the extracted R/C are unchanged. A profile of routed SG13G2 blocks
  is in `docs/design/sg13g2-parasitics-compute-profile.md`.
