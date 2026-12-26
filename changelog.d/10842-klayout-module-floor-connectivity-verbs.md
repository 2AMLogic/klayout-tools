- **`klt components`, `klt erc`, `klt power`, `klt tap-distance` and
  layout-input `klt em` refuse a `klayout` module below the supported floor
  by name** (issue #10842). #10822 gave `klt extract` and `klt lvs` that
  refusal; these verbs still died mid-run on `klayout==0.28.17.post1`, each
  with an `AttributeError` on `LayoutToNetlist.polygons_of_net` -- a
  traceback, and no error envelope under `--format json`. Each now calls the
  same shared `build_identity.require_supported_klayout` guard before it
  reaches that API, with its own error type (`ComponentsError`, `ErcError`,
  `PowerError`, `TapDistanceError`, `EmError`), so a below-floor version
  exits `1` with the message naming the installed version, the
  `klayout>=0.30` minimum and `pip install 'klayout>=0.30'`: the usual
  stderr line under `--format text`, the error envelope on stderr with empty
  stdout under `--format json`, never a traceback. Only the paths that reach
  that API refuse. `klt erc --check <report> --rerun` is refused like a fresh
  run, while `--validate-spec`, `--pnr-response` and a cheap `--check` read
  no layout and are unchanged; a geometry-only `klt tap-distance`, and a
  `--tap-net` with no `--net-spec` (still `unsupported`), are unchanged; a
  mesh-input `klt em` solves as before. `klt drc`, `klt gen`,
  `klt gen-compose` and `klt fill` call no API the old module lacks and
  carry no guard. The shared message no longer names only
  `extract`/`lvs`/`pex`: it says the module predates API that this command is
  built on. The version comparison is unchanged -- `0.30` and every later
  release, development, release-candidate and local builds included, run as
  before. `src/klayout_tools/erc.py` and `src/klayout_tools/tap_distance.py`
  sit at their file-size ratchet ceilings, so each pays for its two new
  lines by reflowing docstrings to the 88-column width, with no change of
  words beyond the refusal they now document. Documented in the exit-code
  tables of `docs/cli/components.md`, `erc.md`, `power.md`,
  `tap-distance.md` and `em.md`, and in
  `docs/design/klayout-engine-version-pin.md`'s "Engine version
  compatibility" section.
