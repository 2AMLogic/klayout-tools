- Curated sky130 DRC discloses the Magic edge-direction rules that poly and
  met1 to met5 leave unchecked (#10417). A checked `poly.angle.1` (66/20) or
  `met1.angle.1` to `met5.angle.1` (68/20 to 72/20) now appears in
  `coverage.approximated_rules`, including on a clean run. Each entry names
  Magic's `angles allpoly,polyfill 90` (x.2) or `angles allm1,m1fill 45` to
  `angles allm5 45` (x.3a). A 45-degree poly chamfer and a 2:1 metal jog
  still read clean, because the rules stay the KLayout runsets' corner
  bounds; no verdict changes. The sky130 deck content hash changes from
  `9ed4b5a0…` to `c1d55ff7…`. Regenerate sky130 reports and update
  `--expect-deck-hash` pins. For a report with the old hash,
  `klt drc --check` exits 3 and `klt signoff` reports `deck_drift: stale`
  on the citation.
