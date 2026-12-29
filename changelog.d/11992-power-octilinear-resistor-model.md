- **`klt power` now solves 45-degree supply geometry** (#11992). A merged
  polygon with diagonal edges, such as a mitred bus, gets a centreline
  resistor model (each run at its width perpendicular to flow) instead of
  leaving its whole island unsolved; `warnings` says where it was applied.
  It covers unbranched conductors with 45-degree mitres and square width
  steps; anything else stays unsolved with a reason.
  Manhattan-only layouts report as before.
