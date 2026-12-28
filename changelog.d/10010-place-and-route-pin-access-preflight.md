- **`klt place-and-route` warns before routing when the signal range
  restricts standard-cell pin access** (#10010). For example, under
  `met2`-`met5`, sky130hd signal pins confined to `li1` require stacked
  vias. Global-route guides missed pins on two small probes that still
  routed to zero violations. A narrowed range may contribute to the
  `DRT-0218` failure reported on a larger block (#10008).
  The warning names the range, excluded layers, an example pin, and the
  narrowest range that puts every affected pin within one via. It appears
  on stderr before the first stage, in a successful response's `warnings`,
  and as a possible cause in `error.message` if routing fails with
  `DRT-0218`. The run proceeds after a warning. See “Standard-cell pin
  access below the signal range” in `docs/cli/place-and-route.md`.
