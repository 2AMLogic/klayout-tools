- **`klt extract --probe` works on a FinFET deck** (#10828). `--deck asap7`
  refused `--probe` by name, so an agent could not ask which net a gate finger
  is on before declaring a `klt erc` `floating_gate_allowed` box, and `klt erc`
  reports a whole column of fingers across abutting rows as one gate. The probe
  now reads the connectivity `klt lvs` compares with: `poly` is the gate after
  `GCut` is subtracted, `well` the n-well (the deck registers no tap conductor)
  and `metal<i>` the deck's metals; `LIG` and `LISD` carry connectivity but are
  not roles. A gate wired to a source/drain only through `LIG`/`LISD` reports
  the same `net` and `cluster_id` as that source/drain; a gate over a channel
  with nothing on it is found on a net whose only device terminals are gates;
  two fingers that share a column across a row boundary are two nets. An
  unlabelled, unwired dummy gate reports `found: false`, the same as empty
  space, because the purge removes a net with no device terminal and no name,
  so the probe does not settle that case by itself; `docs/cli/extract.md`
  ("Reading a probed gate") says how each class reads. The rows are the planar
  `probes[]` shape, from the flag or a request document, and planar `--probe`
  behaviour is unchanged. On a FinFET layout that places child cells, probes
  are answered on a flattened copy of the top cell, and their `cluster_id` is
  negative: it tells `probes[]` rows apart and indexes no `nets[]` row. There an
  unlabelled net is `net: null` with `found: true`, because the copy's `$N`
  can name a different net in `devices[]`. Every other FinFET refusal stays, including
  `--critical-net` / `--parasitics-net` with a `probe:` selector: the
  `--parasitics-net` refusal now also covers a list made only of `probe:`
  selectors, which lifting the `--probe` refusal would otherwise have let
  through unresolved. `docs/cli/erc.md` states beside `floating_gate_allowed`
  that a reported gate is every row's fingers at one x, so a box covers the
  whole column and a floating finger in a column contacted elsewhere is not
  reported.
