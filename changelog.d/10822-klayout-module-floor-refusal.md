- **`klt extract` and `klt lvs` refuse a `klayout` module below the
  supported floor by name** (issue #10822). `pyproject.toml` declares
  `klayout>=0.30` as a floor, but an install made with `--no-deps` beside an
  older module bypasses it; on `klayout==0.28.17.post1` (whose module
  reports `0.28.17-1`) `klt extract` and `klt lvs` died mid-run with
  `AttributeError: 'Netlist' object has no attribute 'top_circuits'`. Both
  now check the imported module's version before any engine runs --
  `ExtractError` for `klt extract`, `LvsError` for `klt lvs` -- so a
  below-floor version exits `1` with a message naming the installed
  version, the `klayout>=0.30` minimum and `pip install 'klayout>=0.30'`:
  the usual stderr line under `--format text`, the error envelope on stderr
  with empty stdout under `--format json`, never a traceback. The same
  refusal reaches `klt extract --check <report> --rerun`,
  `klt lvs --check <report> --rerun` and an extracting `klt pex` (wrapped
  as a `PexError`). Only a version known to be below the floor is refused:
  `0.30` and every later release run as before, and an unresolvable or
  unparseable version does not block. `--check` without `--rerun`,
  `--version` and `--backend batch` submission run no engine and are
  unchanged, as are the dependency declaration and the version policy.
