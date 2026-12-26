- **`klt place-and-route` reports, before placement, which macro pins sit on
  no routing track.** The detailed router gives a terminal an access point
  only where a routing track crosses one of its pin figures, and prints
  `[WARNING DRT-0418] Term <instance>/<pin> has no pins on routing grid` for
  the rest when the route stage starts. Such a pin stays unconnected however
  long routing runs, and a macro whose pins are narrower than the pitch of
  their layer has a track through each pin only where its origin puts one.
  The floorplan stage entry now carries `macro_pin_tracks`: per macro of
  `request.macros` the pins no track crosses, by name, and the nearest origin
  at which every checked pin is on a track. The rule is the router's own,
  evaluated in database units on the track patterns `make_tracks` wrote and
  read back from OpenDB. A macro with off-track pins adds a `warnings` entry
  that is also written to stderr when the floorplan stage finishes. Set
  `macros[].require_pins_on_track` to fail the floorplan stage instead, exit
  `1` with code `macro_pins_off_track`, naming the macro and its pins. On
  the test design (met3 at 0.68 µm, met4 at 0.92 µm, 0.38 µm pin squares) the
  report names exactly the terminals `DRT-0418` names at six origins and
  orientations, including a polygon pin, and the router prints no warning at
  each reported origin. A check that cannot run is `unmeasured` with a
  reason and null totals. If OpenDB cannot return one pin’s figures, the
  report names that pin and strict mode still catches confirmed failures on
  other pins. All fields are additive; no
  `schema_version` bump. The origin is never moved and a pin on a track can
  still get no access point: see "Macro pins on routing tracks" in
  `docs/cli/place-and-route.md` for its limits. (#10922)
