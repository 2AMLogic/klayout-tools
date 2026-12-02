- **`klt synthesize` reads the resolved Liberty once for its leakage and
  missing-area reporting** (#8679, 2026-12-02, behaviour-preserving —
  `schema_version` unchanged): `leakage_power_nw`/`leakage_by_type_nw` and
  `cells_without_area` both derive from the Liberty's `cell (...)` groups, but
  the two calculations each opened and walked the whole library (the parser
  cache spared only the second parse, not the second ~13 MB read for
  sky130). One read and one walk now serve both; empty instance counts still
  read nothing, and the empty, partial-coverage, unavailable and error
  results are unchanged.
