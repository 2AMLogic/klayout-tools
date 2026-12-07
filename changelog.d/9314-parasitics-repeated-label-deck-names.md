- **`klt extract --parasitics`: the report names a repeated label's nets the
  way the written deck does** (#9314, additive JSON plus a corrected
  `hub_net` value). One label drawn on several disconnected nets is written
  as the distinct nodes `NAME`, `NAME$1`, `NAME$2`, ... (`NAME_1`, ... under
  `--safe-spice-names`), but `parasitics.nets[]` named every one of them by
  the bare label: `hub_net` said the hub of four nets was one node while the
  deck said four, so a reader attaching the report's per-net R/C to the deck
  collapsed those nets. Each `parasitics.nets[]` entry now carries
  `spice_name`, the deck's own spelling of its net (read off
  `NetlistSpiceWriter` itself, never re-derived; present with or without the
  flag, and equal to the `nets[]` `spice_name` of the same `net_id` on a
  flagged report), and `hub_net` is the deck's spelling of the hub node —
  for a star net the same value as `spice_name`, for a net with no device
  terminal its unique `__par` node as the deck spells it. `net`,
  `terminals[].leg_net`, `segments[]` and `coupled[].net` are unchanged. A
  net whose label is plain and unique reports `hub_net` exactly as before;
  a label the writer escapes (a `-`) or the safe-name pass renames (`A|B`)
  now follows the deck in `hub_net`/`spice_name` where the report used to
  keep its own spelling. See `docs/cli/extract.md`, "JSON `parasitics`
  block".
