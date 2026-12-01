- **`klt extract` gives a flavoured NMOS inside an isolation island that
  island's body net** (#8337, `klt extract` `schema_version` unchanged): a
  gf180mcu `Dualgate` 6 V NMOS (or `10v0_asym_n` LDNMOS) inside a `DNWELL`
  island used to report its body as the deck-wide `vsubs`, while its own P+
  tie resolved to the island net. It now takes the island net,
  `vsubs_iso<n>` or the tie's label, as a default-class NMOS already did, so
  `klt lvs` can match a reference that gives the device its own body
  terminal. Layouts with no flavoured NMOS inside an island extract
  unchanged.
