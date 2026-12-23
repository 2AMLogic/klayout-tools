- **`klt signoff --attest N --inventory INV` now shows a control character in
  the inventory's `description` as a visible escape** (#10332): the
  generate-mode text report printed the disclosure raw on its `description:`
  line, and the inventory is a committed file -- one a contributor's PR can
  shape -- so an ESC in it drove the terminal and a CR or LF forged report
  lines. The value now shows every C0, DEL and C1 character as the escape
  `repr` gives it (`\x1b[31m`, `\r`, `\n`, `\x7f`) and stays on one line,
  for both the inventory and the stream (item 2) producers. The `inventory:` /
  `stream:` / `input set:` and `manifest entry:` lines and a description
  holding no control character print as before, printable non-ASCII included.
  JSON output, the written envelope and the exit status are unchanged.
