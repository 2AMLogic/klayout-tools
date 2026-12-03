- **`klt drc --deck sky130` now says in plain words that nsdm/psdm implant
  enclosure and overlap are unchecked** (#8663, 2026-12-02): a bare 2 × 2 µm
  box on diffusion (`65/20`) or tap (`65/44`) with no implant drawn reports
  `clean` with zero violations, and the only hint was seven ids
  (`n/psdm.5a`/`5b`/`6`/`7`/`8`/`10a`/`10b`) inside a 348-entry
  `coverage.unmodeled_rules` that the text report cuts off after eight. The
  curated sky130 `coverage` block gains **`unmodeled_notes`**, one
  `{topic, rules, description}` object per group of unmodeled rules; the
  sky130 deck declares `implant_enclosure_overlap`, whose description says the
  deck does not check implant enclosure of diffusion and tap, implant overlap,
  or implant area (`10a`/`10b` are the area rules), and that a clean verdict
  says nothing about them. The text report prints the same wording as a
  `warning:` line. It describes the deck, not any shape, so it appears whether
  or not the stream draws the implant layers. **Additive JSON**: the key is
  absent for every other deck and for `--engine klayout`; `status`,
  `violations`, `rule_counts`, the seven ids in `unmodeled_rules` and exit
  codes are unchanged, so no `schema_version` bump. Nothing is newly checked:
  the implant geometry rules themselves remain unmodeled. See
  [`docs/cli/drc.md`](docs/cli/drc.md)'s "`coverage.unmodeled_notes`".
