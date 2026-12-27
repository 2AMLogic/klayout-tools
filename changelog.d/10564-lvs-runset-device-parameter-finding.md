- **`klt lvs` with `engine: "klayout-runset"` names a device whose parameter
  or class is wrong** (#10564). A device pair that the runset's compare paired
  by connectivity but graded `MatchWithWarning`, because its parameters or
  device classes do not compare equal, was counted in `counts.devices.matched`
  and produced no finding, so the report showed only `net.unmatched` errors
  on the nets it touches. It is now a `device.property` error that names both
  devices and carries `layout_parameters` and `reference_parameters` in
  `details` (plus `layout_class` and `reference_class` when the class names
  differ), and it is no longer counted as matched. The grade is the runset's
  own, so a value inside the tolerance the runset declares stays a match.
  `status` and the exit code are unchanged: such a report was already a
  `mismatch`.
