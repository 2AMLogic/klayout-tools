- **`klt layout-plan execute` / `klt gen-compose` name why an automatic plane
  climb lost** (issue #8625, 2026-12-02, no JSON shape change — no field added
  and no `schema_version` bump): a leg the router tried to lift onto a higher
  metal plane, and that failed on every plane, kept only the pre-climb verdict
  ("route to a `layer_role` with a metal2/via stack instead ...") — advice the
  router had just followed and failed. The leg's `reason` (so
  `nets[].legs[].reason`, `unrouted_reasons[]` and `drc_hints.notes`) now keeps
  that verdict and appends `; plane climb: <plane> rejected: <why>; ...`, runs
  of planes rejected for the same wording collapsed to `<lo>..<hi>` (only
  planes that are neighbours in the metals stack share a run, so a plane the
  cross-block fallback already tried is never swallowed into one), at most
  three runs quoted. `blocking_net` is filled from the nearest rejected plane
  that names a blocker when the verdict named none. A leg the climb never
  attempts (caller-named plane, caller waypoints, a rejection a higher plane
  cannot lift) keeps its reason byte-for-byte. **String-matching consumers:**
  the reason of a climbed-and-lost leg is longer; match on its prefix, not on
  equality.
