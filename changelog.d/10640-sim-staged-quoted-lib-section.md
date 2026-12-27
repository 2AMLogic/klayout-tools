- **`klt sim` ships the nested libraries of a `.lib` section selected by a
  quoted name** (#10640). ngspice ignores the quotes around a section name, on
  the calling card and on the section header alike. The off-host stager
  compared both with the quotes on, so `.lib m.lib "tt"`, or `.lib m.lib tt`
  into a library whose header reads `.lib 'tt'`, shipped the library without
  the libraries that section reads. The deck ran locally and failed on the
  runner with `Could not find library file`. Both names are now read as
  ngspice compares them, so the issue's deck measures -1 mA from the staged
  files. A quoted name of another section still ships only that section's
  libraries. If a name is defined more than once, only its first definition
  supplies nested libraries, including when that definition comes from an
  inline include. As in ngspice, a header on a library's first line does not
  count when it carries a comment or is split by a `+` line, and a header split
  that way anywhere else does.
