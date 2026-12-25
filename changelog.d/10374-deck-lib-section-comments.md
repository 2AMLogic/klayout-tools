- **Fixed** (#10374). In `klt sim` deck-list requests, a `.lib <section>`
  definition that carries a trailing `;`/`$` comment is now read as a
  definition inside a library file, one the deck reaches through
  `.lib <file> <section>`, at any nesting depth. ngspice finds that section,
  so the library is staged and no file named after the section is looked
  for: `includes` names the library and `host_resolved` gets no entry for
  the header. The header and its comment ship as written. In the deck
  itself, or in a file reached by `.include`, the commented form is still
  rejected by name.
