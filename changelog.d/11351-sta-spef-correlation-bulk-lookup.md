- **`klt sta` correlates a caller-supplied SPEF with one bulk `get_nets`
  per corner** (#11351). The pre-`read_spef` name check ran one OpenSTA
  pattern search per SPEF name, each over the whole linked design: a caller
  reported that a 108 MB, 80,000-net SPEF on a DEF with roughly 660,000
  instances never reached `read_spef` within 1,700 s. The linked design is
  now enumerated once and both `spef_annotation` count pairs match names
  exactly against each net's `get_full_name`. `nets_annotated`/`nets_total`
  and `design_nets_annotated`/`design_nets_total` keep their meaning, the
  design-side eligibility rules and the 20-name missing-net sample are
  unchanged, and bus and hierarchical names correlate as before. See
  `docs/cli/sta.md`.
