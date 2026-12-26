- **`klt netlist` refuses a deck that names its temporary netlist directory** (#10777).
  A symbol's `spice_sym_def` may include a file through `$netlist_dir`, the
  directory xschem writes into. `klt netlist` points that at a private
  temporary directory it removes before returning, so the export used to
  report `generated` with no warning while the deck held
  `.include <temp dir>/amp.txt`, a path that does not exist and is new on every
  run, so `--check` straight after reported `drifted`. xschem also reads that
  include while netlisting, to take the symbol's pin order from its `.subckt`
  line, and the directory is empty, so the instance line took the symbol's
  order instead of the file's. The export now exits 1 with
  `error.code: "netlist_dir_leak"` before anything is written or compared:
  every delivered deck is read for the directory's path (with `--output-dir`,
  the top deck and each split sibling), and xschem's stdout report of an
  include it could not open there fails the run too, which covers a split
  sibling `-o` omits. A bare `$netlist_dir` (`cd $netlist_dir`) counts too.
  There is no flag to accept it; refer to the file by an absolute path, or by
  `tcleval(.include [abs_sym_path amp.txt])` with the file's directory on
  `XSCHEM_LIBRARY_PATH`. Under `--backend batch` the runner's `klt` applies
  the check and its code is reported. See
  `docs/cli/netlist.md`, "A deck that names `$netlist_dir` is a failure".
