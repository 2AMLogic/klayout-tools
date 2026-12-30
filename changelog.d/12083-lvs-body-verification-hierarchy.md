- **`klt lvs` `body_verification` now covers the whole layout hierarchy**
  (#12083). The body check read only the selected top circuit's own devices, so
  a hierarchical compare with its MOS devices in leaf cells reported
  `unchecked`, and a top with its own devices could report `verified` while a
  body lower down was untied. `inspected_count`, `device_count`, `findings` and
  the `device.body_unverified` warnings now count every device placement under
  the top, so reports on hierarchical layouts can change: `klt lvs --check
  --rerun` of such a committed report shows `body_verification` drift. Verdict
  grading (`status`) is unchanged. With `options.flatten_layout`, a labelled net that
  stays inside a subcircuit is no longer mistaken for an anonymous one, and a
  substrate net inside one is no longer taken as tied.
