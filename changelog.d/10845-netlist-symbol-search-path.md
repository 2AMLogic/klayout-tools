- **`klt netlist` lists the symbol search path in `unresolved_symbol` errors** (#10845).
  The error said "fix the symbol path or library" without naming the path, so
  a PDK symbol that resolved on one klt version and not on another looked
  like a broken project. The local backend's error now lists every
  `XSCHEM_LIBRARY_PATH` entry xschem searched, in order, for both the
  `IS MISSING` marker and the stderr lookup failure, and labels what klt
  itself added: a `--symbol-path` directory, the working directory and the
  stock `devices/` library. Other entries are xschem's default or an rc
  file's. The forced `--tcl` command reports the path before and after it
  appends the stock library; its report lines are kept out of
  `diagnostics`, and netlist bytes do not change. Under `--format json` the
  list is `error.symbol_search_path`. Where no path could be read, the error
  says the search path is unavailable instead.
  `docs/cli/netlist.md` now states the version floors for PDK symbol
  resolution: a resolved PDK reaches the rc file from 0.9.0, and stock
  `devices/` symbols resolve under an rc file that resets the path from
  0.10.8, with the 0.8.0 workaround.
