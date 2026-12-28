- **`klt place-and-route`: zero-capacity GCells that survive the checked
  detour are a channel-capacity limit, documented with a reduced case**
  (#10149). The sky130 OpenRAM SRAM obstructs `met1`-`met4`; the global
  router also blocks the top signal layer wherever the layer below is
  obstructed, so a macro obstructed through `met4` has no capacity on any
  signal layer. When the pin nets facing a macro's channel outnumber the
  channel's tracks, FastRoute routes through the interior and the CUGR retry
  ends with overflow on legal resources; more iterations do not change that.
  `tests/fixtures/place_and_route/blocked_gcell_sram_stack.lef` and three
  live tests reproduce this at sky130-npu's bank spacing and show the same
  stack routing clean below the channel's demand. No routing behaviour
  changes. The limit and the workaround for sky130-npu#43 and
  sky130-riscv-soc#37 are in `docs/cli/place-and-route.md`.
