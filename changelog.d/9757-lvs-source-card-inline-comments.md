- **LVS ignores inline comments when reading selected source cards** (#9757).
  A semicolon, or a `$` standing alone as a token, ends the current physical
  line. A `+` continuation can still supply the second node, and a card with
  only one node reports its original line number in the request error.
