- **`klt sim`'s two width advisories now read MOS cards with one shared
  reader, which fixes three misreads and aligns two reading rules in the
  advisory `model_bin_range_preflight` warning and the post-hoc
  `model_bin_range` message** (#9229, 2026-12-07; advisory diagnostics only, no netlist is
  rejected and no JSON field is added or removed): the width-ceiling culprit
  finder and the library bin lookup (`sim_model_bins.find_miss`) each carried a
  byte-identical copy of the `M`/`X` card regexes with its own line loop, and
  each misread what the other handled. Both now go through
  `sim_model_bins.iter_mos_cards`, so: (1) a `w=`/`m=`/`nf=` inside an inline
  `;` or `$` comment no longer reaches either scanner (a 10 um device with
  `$ was w=180u` no longer draws a false warning, and is no longer named as the
  `modelname` abort's cause); (2) a `+`-continued card is read whole by the
  culprit finder, so a genuine 180 um device written across a continuation is
  now flagged (the bin lookup already did this); (3) the bin lookup applies
  the #5802 bare-literal rule on `X` cards, so a sky130-wrapper card such as
  `XM1 ... W=10 L=0.5` is read as micrometres, not metres, and no longer
  reports `w_um: 10000000`; (4) the bin lookup no longer evaluates a braced
  literal such as `w={10u}`, matching the culprit finder, which already
  skipped it as an expression; (5) param keys reach both scanners
  lowercased, so a card carrying both `w=` and `W=` now takes the later one in
  both. The ~100 um threshold, the `m=`/`nf=` selection rules and the
  `could not find a valid modelname` post-hoc diagnosis keep their roles.
