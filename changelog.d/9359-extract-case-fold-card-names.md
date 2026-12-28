- **`klt extract --parasitics` refuses a deck whose parasitic card names differ only by case, not only one whose layout names do** (#9359, 2026-12-08).
  Every parasitic card is named after its net's layout name with each unsafe character
  replaced by `_`, but the #7091 safeguard compared the layout names before that
  substitution, so two nets whose names only meet afterwards were never compared: the
  merged `A,B` (written `A|B`) beside a literal `a_b` wrote the deck with the cards
  `RA_B_t0` / `Ra_b_t0` and `CA_B` / `Ca_b`, duplicate devices to ngspice, and no
  diagnostic. The refusal now compares the names the cards take — the writer's own
  substitution, then an ASCII fold — and its message names both the nets and the card
  names they take (`nets 'A|B', 'a_b' become parasitic card names 'A_B', 'a_b'`), before
  the output is opened. Nets that differ only by non-ASCII (`ß` beside `SS`) and names
  that become one card name (`ß` beside `_`, a literal `A_B` beside a merged `A,B`) still
  write: the writer keeps the latter's cards apart with its `_dup<n>` suffix.
