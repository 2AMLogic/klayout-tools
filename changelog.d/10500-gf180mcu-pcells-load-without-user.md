- **`klt gen --list-pdk-pcells`, `klt gen --pdk-pcell` and `klt pdk
  pcell-check` load open_pdks gf180mcu's `gf180mcu_klayoutapi` library when
  `USER` is unset** (#10500; no JSON field change). The vendor package
  `klayout_api_cells` evaluates `os.environ["USER"]` while it is imported, so
  in a service or CI environment without that variable the package was
  reported `unavailable` with `KeyError: 'USER'`, and every cell in it,
  including an ordinary `nfet`, failed as an unknown library. When `USER` is
  unset, klt now supplies the process's account name (`getpass.getuser()`)
  while each vendor package loads and removes it again afterwards; a `USER`
  the caller sets is passed through unchanged. Where no account name can be
  looked up (a container uid with no passwd entry), the package is still
  `unavailable`, and its `reason`, which the generation error repeats, now
  says to set `USER` to the local service account name and retry. See
  `docs/cli/gen.md`, "`--list-pdk-pcells` JSON".
