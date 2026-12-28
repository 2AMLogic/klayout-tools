- **`layout.hierarchical` accounts for every `extract_netlist_from_layout` parameter** —
  the opt-in's refusals are derived from one table keyed by signature parameter, and
  the test suite fails on a parameter that is neither forwarded, refused, shared with
  the flat body, inert without a refused option nor a listed limit. `dotted_renames_out`
  is now filled on the hierarchical path as on the flat one; `net_locations` stays a
  documented limit, listed with its reason (#11549).
