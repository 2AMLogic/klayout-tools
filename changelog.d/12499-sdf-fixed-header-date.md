- **`klt sta` and `klt place-and-route` deliver SDF files with a fixed header
  `DATE`** (#12499). OpenSTA's `write_sdf` stamps the wall clock into the
  header, so two exports of the same design, corner and constraints differed
  in that one line and never shared a digest. Both verbs now replace the value
  with `(DATE "Thu Jan 01 00:00:00 1970")`, the value `klt extract --spef`
  gives `*DATE`, before any time-unit rewrite and before hashing. Only the
  quoted value changes, and a file with no `DATE` clause gets none. `klt sta`'s
  `sdf.content_hash` and `klt place-and-route`'s `spef_sta.sdf_content_hash`
  are still digests of the delivered bytes, so they now match between such
  runs and still change with any delay. `klt place-and-route --check --rerun`
  no longer reports drift at `spef_sta.sdf_content_hash` for the timestamp
  alone; a report committed earlier carries the digest of a dated file and
  reads `drifted` there until regenerated. No report field or `klt sta --check
  --rerun` rule changes: that verb still leaves `sdf.content_hash` out of its
  comparison.
