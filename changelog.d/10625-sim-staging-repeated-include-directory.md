- **`klt sim` on `batch` and `remote` searches the directory of every path to
  an included file** (#10625). When a netlist included one file by two paths,
  for example through a symlink, the stager searched only the first path's
  directory. It could ship a different `params.cir` than ngspice loads locally
  and still report `pass`, or refuse a netlist that runs locally. The second
  path's directory is now searched from that include on. It is left out when
  its path holds a space, a tab or one of `& ' , ; < > \ {`, because ngspice
  stops searching such a directory (#10634). Resume keys change for a netlist
  whose staged files change.
