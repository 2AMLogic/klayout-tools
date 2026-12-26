- **`klt place-and-route` can connect obstructed boundary macro supply pins**
  (#11122). The opt-in `macros[].pg_pin_stubs` draws a same-layer stub from the
  power grid into each boundary `USE POWER`/`USE GROUND` pin, for pins the
  macro PDN grid cannot via down to (`PDN-0006`). Every `request.power` run
  with macros now also reports `power.macro_pg_pins`: the supply pins no wiring
  of their net touches, with a `warnings` entry, or `unmeasured` when the DEF
  does not allow the check.
