- docs: Explain `post_route_sdf` triplets in the place-and-route SDF export
  guide (#11545). `min` and `max` come from the early and late analysis points,
  and `typ` is their arithmetic mean before rounding. A single corner can
  still yield distinct members, for example when a timing check evaluates
  different slews or a driver sees different early and late loads. The guide
  describes which inputs affect the values and how propagated clocks since
  **v0.10.11** (#10681) can change an export for a design with a clock tree.
