- **`klt extract --parasitics` and `klt pex` take their parasitic coefficients
  from a user-supplied file** (#11236): `--parasitics-file <coeff.json>` replaces
  the deck's curated R/C tables, and without `--deck` the file's `layers` block
  is the deck, so a process with no curated deck extracts with its own numbers.
  Unknown or missing keys, wrong list lengths and negative or non-numeric values
  are errors naming the key; `null` says a role is not modelled and stays in the
  existing gap reports. The report's additive `parasitics.coefficient_file`
  names the file and its SHA-256, and `klt extract --check` verifies it
  (`--rerun` replays it). `klt pex --check` re-hashes it too. A
  deck-less report has `deck: null` and `provenance.deck` pinning the file.
  `klt pex --engine klayout-runset` takes the merged route with the flag, where
  matched runset nodes carry the file's ground and overlap terms, plus
  sidewall coupling for nets selected with `--critical-net*`.
  A metal level whose coefficient is `None` is now a conductor with unknown
  sheet resistance in the cut inventory and the resistance graph, which reports
  `sheet_resistance_unknown` for its nets; no shipped deck has such a level.
