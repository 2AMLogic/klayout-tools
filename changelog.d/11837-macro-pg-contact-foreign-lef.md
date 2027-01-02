- **`klt place-and-route` measures macro supply-pin contact for a macro
  whose LEF has a `FOREIGN` statement** (#11837). `power.macro_pg_pins` came
  back `"unmeasured"` ("the LEF reader resolved no pin geometry for instance
  ...") for every such macro — including each one `klt lef-abstract` writes,
  which always emits `FOREIGN` — because KLayout's LEF/DEF reader takes the
  `FOREIGN` cell in place of the LEF geometry and leaves the placed macro
  empty. The check now reads the pin geometry from the LEF at the DEF
  placement, whatever `FOREIGN` names and however far its point shifts; the
  DEF-to-GDS merge keeps honouring `FOREIGN` as before.
