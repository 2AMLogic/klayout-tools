- docs: `docs/cli/place-and-route.md`'s "SDF export" section now has an
  "SDF `min:typ:max` members" subsection (#11545) stating, against the
  pinned build's OpenSTA source and a live run, what the three members of a
  `post_route_sdf` triplet are: `min` and `max` are the arc's delay at the
  session's early and late analysis points and `typ` their arithmetic mean,
  never a Liberty `typ` column. It says which request inputs reach them (the
  liberty corner, the SPEF parasitics through each driver's load, and the
  clock mode; no derate, operating-condition or boundary-load setting is
  applied, and the clock period does not reach the delay tables), that
  distinct members on a timing check are the normal output for a
  single-corner Liberty wherever early and late slews differ, and that
  **v0.10.11** (#10681) is the release from which the post-route SDF of a
  design with a clock tree differs. No behaviour change.
