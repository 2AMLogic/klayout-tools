- **`klt place-and-route` estimates `sg13g2_stdcell` wire parasitics with the IHP PDK's fitted RC, not the tech LEF's** (#12167).
  Placement, CTS, route, corner-sweep, `--eco` and timing-model sessions now
  declare the IHP-Open-PDK v0.3.0 layer and via RC fit with `set_layer_rc`, so
  SG13G2 slacks, repair decisions and buffering differ from earlier releases.
  `TopMetal1`/`TopMetal2` keep tech-LEF values. `library.wire_rc` still sets
  signal and clock RC, which affects the placement estimate only. The new
  `applied.wire_rc` response field names the model behind each estimate. Other
  libraries are unchanged.
