- **`klt signoff --attest` preserves existing record-format envelopes**
  (#11724). A plain refresh over a record-format envelope previously exited
  `0` and left its records file orphaned. A plain or `--skip-local-only`
  refresh now exits `1` and names the destination. Pass `--records <file>`
  to renew the pair. For item 2, choose a different output or, with
  `--skip-local-only`, name its committed stream envelope.
  `--update-tool-pin --output` exits `2` on a record-format destination
  and preserves the inventory. Classic writers check the format before
  running inventory commands and again under the POSIX publication lock.
  A plain refresh also refuses an unreadable output. To switch to classic
  format deliberately, remove the old envelope and records file first.
