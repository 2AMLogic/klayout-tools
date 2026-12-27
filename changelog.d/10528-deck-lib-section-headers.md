- **Fixed** (#10528). In `klt sim` deck-list requests, the closure scan
  now reads the `.lib <section>` headers ngspice reads inside a library
  file: a trailing `// c` or `$c` comment, and a section name that follows
  on `+` lines, with or without a comment on the `.lib` line. The library
  is staged with its bytes unchanged, and no file named after the section
  is looked for. A file that any `.lib <file> <section>` reference reaches
  is read as a library however the deck reached it, so a file reached by
  both `.include` and `.lib` plans as well, and a `.lib <file> <section>`
  reference inside a library takes the same comment forms. In the deck
  itself, or in an included file that no `.lib` reference reaches, these
  forms are refused as before.
