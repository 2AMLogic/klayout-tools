- **`klt sim` deck-list requests stage a nested relative include in ngspice's
  search order** (#10464). The deck-list scan resolved a relative
  `.include`/`.inc`/`.lib <file> <section>` inside an included file beside the
  file carrying it. ngspice instead tries the working directory and the
  directory of every file it has read, in read order, and loads the first
  match. A deck whose nested include named one file beside the deck and
  another beside the carrier therefore staged the wrong one -- a one-unit
  `local` deck-list run read `v(out) = 0.6667` where ngspice, run in the
  deck's directory, read `0.5` on the same deck -- and a target that existed
  only beside the deck, or in a directory an earlier sibling include had
  brought, was refused as missing. The scan now walks the deck in the
  engine's read order -- includes depth-first in text order, each library
  file whole once the deck has been read, then the `.lib` references inside
  the selected section -- resolves every relative target through the one
  search the corner path shares (`IncludeSearchPath`, #10229), and stages
  each file at its path relative to the deck's directory, where the engine
  finds it inside the unit as it did where the deck lay. A file the engine
  loads from above the deck's directory is refused before launch by an error
  that names the directive and the file. A `pre_osdi` inside an included
  file is looked up beside the deck, as ngspice does. A `.lib` reference in
  a library section the deck never selects is no longer followed, and a
  missing target's error names the carrier and every directory searched.
  `includes` and `host_resolved` are listed in the deck's own order. A
  directory below the deck's whose name ngspice splits is searched as ngspice
  splits it. A library's directory is absolute to ngspice, so the names above
  the deck's matter there too: planning follows that, and a local run whose
  unit needs such a directory is refused when the output directory's path
  would be split. A library is read once, however many sections are selected.
  Repeated includes follow their dependencies in each search context, and
  library sections can span included files. Planning rejects a declared
  input that would shadow the selected file and names both paths.
