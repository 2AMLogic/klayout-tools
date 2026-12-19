- **`klt pex`: on a multi-top run `instance_params_not_carried` reads every
  `--top`'s extracted cards** (issue #9422, no schema change — `klt pex`
  `schema_version` unchanged at `2`): the field used to expand the combined
  extraction from the combined report's `top`, which is the *first* `--top`'s
  name and deliberately unused otherwise in multi-top mode, so a call-site
  parameter that a later top's card alone carried was named as not carried —
  a false disclosure, never a missed one. The extracted side is now the
  combined file as a whole, as `docs/cli/pex.md` already described, so the
  field reflects the union of every top's cards; a single-top run is
  unchanged.
