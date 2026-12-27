- **`klt place-and-route` no longer fails the floorplan stage when the macro
  pin gap probe ends OpenROAD** (#11124). Some hard-macro designs exit the
  engine during the probe (`[CRITICAL ORD-2008] unknown master term type`),
  which its Tcl `catch` cannot intercept. The probe now runs in a second
  OpenROAD process over the floorplan checkpoint. If that process fails,
  `stages[0].macro_pin_gaps.status` is `"unmeasured"` with the engine's
  message in `reason`, one `warnings` entry says so and the run continues. It
  appears as its own entry in `engine_logs`.
