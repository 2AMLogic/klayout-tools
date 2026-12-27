- **A `$VAR` after a leading `$PDK_ROOT/` in a `klt drc` request's `deck_file` is expanded again**
  (#11043). Issue #11018 kept a token-prefixed `deck_file` out of the request document's
  ordinary `$VAR` rule so the request's own `pdk_root` could place the token, but that also
  stopped expansion of every variable later in the value:
  `deck_file: "$PDK_ROOT/$PDK/libs.tech/klayout/tech/drc/sky130A_mr.drc"` with
  `PDK=sky130A` failed with `deck file not found: <root>/$PDK/libs.tech/...`, although the
  #11018 entry promised other `$VAR`s in `deck_file` were still expanded. Only the token is
  held back now: the `$VAR`s after it are expanded the way every other request path is, and
  what they produce is a path under the selected root -- the request's `pdk_root` first,
  then the host order (`$PDK_ROOT`, the store install of the variant the expanded suffix
  names). A value that begins with `/` is joined beneath that root rather than replacing
  it, a `~` is a literal directory named `~` (only a leading `~` is a home reference, and
  the token leads), and an unset variable stays as written for the not-found error to
  name. The `--deck-file` flag is unchanged: unquoted, the shell expands `$PDK` itself;
  single-quoted, it stays literal. No JSON field changes.
