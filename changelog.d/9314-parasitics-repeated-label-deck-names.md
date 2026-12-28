- **`klt extract --parasitics`: the report names a repeated label's nets the
  way the written deck does** (#9314, additive JSON plus a corrected
  `hub_net` value for repeated labels). One label drawn on several
  disconnected nets is written as the distinct nodes `NAME`, `NAME$1`,
  `NAME$2`, ... (`NAME_1`, ... under `--safe-spice-names`), but
  `parasitics.nets[]` named every one of them by the bare label: `hub_net`
  said the hub of four nets was one node while the deck said four, so a
  reader attaching the report's per-net R/C to the deck collapsed those nets.
  Each `parasitics.nets[]` entry now carries `spice_name`, the deck's own
  spelling of its net (read off `NetlistSpiceWriter` and the safe-name pass
  themselves, never re-derived, so it is the node the deck's cards carry;
  present with or without the flag), and for a label drawn on several nets
  `hub_net` is the deck's spelling of the hub node — for a star net the same
  value as `spice_name`, for a net with no device terminal its unique `__par`
  node as the deck spells it. A net whose label is drawn once keeps the
  `hub_net` it always had, even where the writer escapes the label (`A-B` is
  written `A\x2dB`) or the safe-name pass renames it (`A_B`): its deck spelling
  is `spice_name` alone. `net`, `terminals[].leg_net`, `segments[]` and
  `coupled[].net` are unchanged. See `docs/cli/extract.md`, "JSON
  `parasitics` block".
