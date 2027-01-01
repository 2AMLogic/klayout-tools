- **Pack, check and publish a block's tagged release with `klt release`** (#12407).
  `klt release pack` builds a reproducible package with compressed GDSII,
  OASIS, the LVS reference netlist, three renders, the signoff manifest
  and report, the DRC and LVS reports cited for T1 items 3, 4 and 11, provenance,
  release notes and checksums. A full release requires the build's complete
  T1 checklist and committed inputs, including every file the grader opens.
  Evidence produced by a command supports only a pre-release, and a manifest
  that sets `redact_coverage_names` is refused.
  Other packages carry a pre-release notice and flag.
  `klt release check` verifies local or published assets, including geometry
  under each top cell, the evidence tying the layout and netlist to their
  reports, manifest pins, deck digests, coverage disclosures and the expected
  block and PDK. For a published package it also
  checks the tag's commit and the release flags. `klt release publish`
  refuses to replace an existing release unless given `--replace-existing`.
  It locks the tag during publication and verifies the public assets.
  See `docs/cli/release.md` for a caller of the reusable
  `.github/workflows/block-release.yml` workflow.
