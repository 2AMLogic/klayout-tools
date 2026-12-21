- **Monte Carlo request preparation resolves the PDK once per distinct library,
  not once per sample per section** (#10187). The `mc_frozen_stat_param` scan
  and the `monte_carlo.instances` declaration scan walk every corner point,
  and a Monte Carlo request lists one point per sample, so each sample's
  `.lib` section re-resolved its library -- and the PDK branch of that
  resolution re-ran `find_pdk` (candidate roots, asset directories, the broken
  symlink walk) every time, returning the record the call before it returned.
  `library_sections` now resolves each declared library ref once per call. On
  the reporter's shape (two process sections, `vary: "mismatch"`,
  `seed_scope: "point"`, synthetic PDK) a dry run made 3 `find_pdk` calls at 1,
  4 and 80 samples where it made 3, 6 and 42; the planned units still grow
  with `n` (2, 8 and 160), and the first-seen order of the pairs, per-section
  library overrides, the unreadable-library rule and the warnings are
  unchanged. The stderr progress line the report suggested is not included.
