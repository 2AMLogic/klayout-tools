- **The `batch` refusal of `models.pdk: "sg13cmos5l"` names the value that
  works** (#11777). SG13CMOS5L runs on a separate fleet image profile that only
  `ihp-sg13cmos5l` selects, but the short family name was checked against the
  default image's inventory and refused with "use one of those variants", which
  read as if the fleet did not ship the PDK. It is still refused before any
  upload or launch, and the message now says to use
  `models.pdk: 'ihp-sg13cmos5l'`. `docs/cli/sim.md` documents the separate
  profile. Refusals of other variants are unchanged.
