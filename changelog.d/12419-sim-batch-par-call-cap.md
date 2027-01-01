- **`klt sim --backend batch` warns before upload when ngspice measurement
  cards exceed 99 `par()` calls per deck.** The warning appears once per
  sweep, including with `--submit-only`. Dry runs show it in both text and
  JSON (#12419).
