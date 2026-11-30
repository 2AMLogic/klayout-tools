- **`klt place-and-route` continues from a DEF whose signal pins are
  already placed** (issue #8293, 2026-11-30, behaviour fix, `klt
  place-and-route` `schema_version` unchanged): with `floorplan.method:
  "def"`, the `place` stage always emitted `place_pins`. OpenROAD rejects
  that (`PPL-0106`/`PPL-0107`) when the DEF already places the pins, as
  any post-IO-placement DEF from LibreLane's `OpenROAD.IOPlacement` does.
  The stage now omits `set_io_pin_constraint`/`place_pins` when the DEF's
  `PINS` section places (`PLACED`/`FIXED`/`COVER`) **every** top-level port
  bit of the netlist. Every other request, including a DEF with only some
  ports placed, gets the byte-identical script it got before.
  `io.pin_constraints` on such a DEF is now a request error naming
  `io.pin_constraints` and `floorplan.def_path`, because those constraints
  could not take effect. No request or response field was added.
