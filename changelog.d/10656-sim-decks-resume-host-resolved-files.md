- **`klt sim --resume` on `local` and `local-parallel` reruns a deck-list unit
  whose deck loads a PDK file that changed** (#10656). An `.include` or
  `.lib <file> <section>` target under `models.pdk_root`, or spelled through
  `$PDK_ROOT`, is read in place and never staged, so no resume key covered
  it: after the file was edited, `--resume` still reported the earlier
  result as `pass`. A unit's completion record now carries the digest of each
  file its host-resolved targets name on this host, and a resume compares
  them; an unchanged file is still reused. Only the file the deck names is
  covered, not what that file loads itself. A unit that names such a file
  reruns once after the upgrade, because its earlier record did not cover
  the file; other units keep their records. `batch` is unchanged (#10639).
  The JSON report is unchanged.
