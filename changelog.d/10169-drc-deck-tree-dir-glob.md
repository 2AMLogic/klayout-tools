- **`klt drc --engine klayout` pins the rule files a deck loads through a
  directory glob** (#10169). The gf180mcu runset names none of its rule files
  by a string literal: it lists them with
  `Dir[File.join(__dir__, 'rule_decks', '*.{rb}')]` and `load`s each one, so
  `provenance.deck.tree` covered the entry script and its five helpers and
  none of the files under `rule_decks/` -- `klt drc --check` reported
  `status: match` after any threshold in them was edited. The deck walk now
  follows that one glob shape (a `Dir[...]`/`Dir.glob(...)` over
  `File.join(__dir__, ...)` of string literals whose matches the script loads
  element-wise), with Ruby's brace expansion, so the tree counts every rule
  file and an edit to one is `provenance.deck.tree.content_hash` drift. The
  same walk feeds the host-command preflight and the `-rd` globals scan, which
  now see those files too. A gf180mcu report committed before this change
  carries a tree hashed over 6 files, so `--check` reports tree drift on it
  once, with no rule file edited, until it is regenerated. Other glob
  spellings (a bare literal pattern, an interpolated segment, a glob whose
  matches are not loaded) are still not followed.
