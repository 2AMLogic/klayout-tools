- **A copy of a metal layer can be declared so it no longer costs nets their
  parasitics** (#11907). On the merged `klt pex --engine klayout-runset`
  route, a source layer/datatype repeating a conductor made an unnamed runset
  layer unidentifiable. The report now names the coinciding pairs
  (`incomplete_geometry[].coincident_layers` and a warning), and a
  `--parasitics-file` can list the unread one in
  `correspondence_ignore_layers`.
