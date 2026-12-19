- refactor(sim): `crossings` measurement entries are now built by the shared
  scalar response builder that `energy` and `stress` use, with
  `CrossingsOutcome.value` exposing the graded value as a read-only
  attribute; the JSON contract is unchanged (#8825).
