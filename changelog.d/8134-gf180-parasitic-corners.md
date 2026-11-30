- `klt extract --parasitics` and `klt pex` support the four published GF180MCU
  interconnect RC corners through `--deck-option parasitic_corner=NAME`. Extraction
  provenance records the selected corner. Omitting it preserves nominal netlists (#8134).
