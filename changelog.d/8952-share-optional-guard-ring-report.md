- refactor(gen): share the optional guard ring's port and gap-note reporting
  across `mos_array`, `diff_pair` and `esd_device` (#8952). The three
  hand-written `_ring_ports`/`_ring_gap_notes` pairs now call one
  `_optional_guard_ring_report` helper; the reported `ports[]` and
  `drc_hints.notes` are unchanged.
