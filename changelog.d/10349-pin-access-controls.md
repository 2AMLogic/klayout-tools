- **`klt place-and-route` accepts opt-in detailed-route pin-access controls**
  (#10349). A `route_pin_access` object sets `via_access_layer`,
  `via_in_pin_bottom_layer`, `via_in_pin_top_layer`, `min_access_points`
  and `no_pin_access`; the initial `detailed_route` pass and every
  antenna-repair reroute receive them. A malformed value, a layer outside
  the routing stack or a one-sided via-in-pin range is a request error
  before OpenROAD runs, and an omitted object leaves the Tcl unchanged.
  The options steer OpenROAD's pin access only: packaged-deck clearance
  still depends on the exported geometry, and `no_pin_access: true` fails
  the route stage with `DRT-0218` in this flow. See “Detailed-route
  pin-access controls” in `docs/cli/place-and-route.md`.
