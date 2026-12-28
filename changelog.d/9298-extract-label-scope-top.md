- **`klt extract --label-scope top` and `klt lvs` `layout.label_scope: "top"` name nets from the labels drawn directly in the top cell only** (#9298, 2026-12-07).
  Extraction is flat, so a label inside an instanced sub-cell landed on
  whatever parent net touched it and joined its string onto the net's name: a
  buffer built from two labelled inverters promoted the net between the child
  pins as `A|Y`, split `A` and `Y` over two nets each, and renamed a
  top-labelled supply `P|VPWR` even with `--top-cell-pins`. The opt-in scope
  keeps sub-cell text off the connectivity graph, so the extraction equals the
  one of the same layout with the child text removed and labelled source cells
  can be instanced as committed; conductors, vias and devices stay recursive.
  The report echoes the applied scope as `label_scope`, `warnings[]` states
  that the extraction is flat and counts the ignored sub-cell labels (in `klt
  lvs` too, whatever `options.flatten_layout` says), and `--check --rerun`
  replays it. Any other value, the pre-extracted `layout.netlist` shape, the
  `klayout-runset` engine and FinFET decks refuse the setting by name. The
  default stays recursive and byte-identical. See `docs/cli/extract.md`, "Top-cell
  label scope", and `docs/cli/lvs.md`, "Reading only the top cell's labels".
