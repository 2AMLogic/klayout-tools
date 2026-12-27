- **`klt signoff --attest N --inventory INV` fits the pin remedy's inventory
  paths for the terminal** (#10365): when an item-9 `klt` pin cannot be
  installed, the generate-mode text report lists every git-tracked inventory
  that shares the pin, and those paths are committed -- one a contributor's
  PR can choose -- but it printed them raw, so an ESC in a directory name
  drove the terminal, a TAB or C1 character reached it unescaped, and a LF
  split a printed re-mint command so its second half read as a forged
  `[PASS]` line. The report now treats the remedy as `--check` does: a path
  holding a C0, DEL or C1 character is shown with `repr`, prints no runnable
  command and points to `pin_remedy.commands` in `--format json` instead,
  while a path without one is listed with its command as before. A remedy
  whose paths hold no control character prints byte for byte as it did.
  JSON output, the written envelope and the exit status are unchanged.
