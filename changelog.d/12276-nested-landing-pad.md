- **The merged runset `klt pex` route keeps the routing R/C of a net with a
  nested via landing pad** (#12276). A pad that the metals above and below
  also cover left its net unmatched, and a `--pins` port on it failed with
  `merged_pin_unresolved`. The net is now matched when the pad has one
  metal's exact outline and its probes on every candidate metal reach the
  same curated net as the rest of that net.
