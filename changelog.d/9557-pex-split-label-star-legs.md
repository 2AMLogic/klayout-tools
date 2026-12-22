- **`klt pex --device-only-leg`: `device_cards_match` no longer reads `false`
  for a label drawn on several nets** (#9557, plus a corrected
  `parasitics.nets[].terminals[].leg_net` and `segments[]` value for such
  nets). KLayout writes one label drawn on several disconnected nets as the
  distinct nodes `NAME`, `NAME$1`, `NAME$2`, ... (`NAME_1`, ... under
  `--safe-spice-names`), but inside the extracted circuit every one of them is
  still `NAME`, so the star, ladder and reduced-network legs were all named
  after the bare label: the second net's `NAME__t0` collided with the first
  net's and came out `NAME__t02`, which the device-only parity check strips
  back to `NAME`. Every device card touching the second net then differed from
  its parasitic-free twin, and the split was flagged unreliable in exactly the
  repeated-sub-cell case. A leg is now named after the node the written deck
  gives its own net (`NAME$1__t0`), so it folds back onto `NAME$1` and the
  parity holds. The node is the one the deck really carries: under
  `--safe-spice-names` the second `Y` beside a drawn `y$1` is aliased `Y$2`
  (`Y$1` would be `y$1` to a case-insensitive reader), so its leg is
  `Y$2__t0` -- `Y_2__t0` in the deck, never a case twin of `y_1__t0` -- and a
  below-top net that shadows a port takes its alias's legs likewise. A net
  whose label is drawn once is unchanged, as is a terminal left on the hub
  itself. See `docs/cli/pex.md`, "Separating device
  representation from parasitics (`--device-only-leg`)".
