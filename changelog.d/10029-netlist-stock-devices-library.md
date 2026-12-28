- **`klt netlist` resolves xschem's stock `devices/` symbols** (#10029). A
  symbol reference carries its directory part (`devices/ipin.sym`) and xschem
  looks it up under each `XSCHEM_LIBRARY_PATH` entry, so the stock library's
  parent — `$XSCHEM_SHAREDIR/xschem_library` — has to be on the search path.
  xschem's built-in default names its compile-time prefix instead, so on an
  install that moved (an `XSCHEM_SHAREDIR` wrapper, an unpack away from its
  build prefix) and under any rc file that resets the path to the PDK's
  directories — the usual sky130 setup — a schematic's `devices/ipin.sym`,
  `devices/opin.sym` and `devices/lab_pin.sym` came out
  `unresolved_symbol` even with `--pdk` resolving the PDK's own symbols.
  `klt netlist` now passes one fixed `--tcl` command, evaluated by xschem
  after every rc file, that appends the *running* xschem's
  `$XSCHEM_SHAREDIR/xschem_library` when it holds `devices/`. It appends, so
  the rc files' entries keep precedence (a PDK's own `devices/<name>.sym`
  wins) and `--rcfile`, `--symbol-path` and the exported `PDK_ROOT`/`PDK` are
  honoured exactly as before; where the stock library is not installed the
  command does nothing. `xschem.argv` in the payload carries the `--tcl`
  pair.
