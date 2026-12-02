- **`klt components` documents a Kelvin-tap (force vs. sense) verification
  recipe** (#8335): a Kelvin resistor's force and sense taps are separate
  Metal1 islands on one poly head, which the gf180mcu deck extracts as one
  end net by design, so `klt lvs` cannot see a force–sense metal strap. The
  new "Kelvin-tap verification (force vs. sense)" section in
  `docs/cli/components.md` gives two copy-pasteable gf180mcu stacks —
  metal-only (Metal1/Metal2/Via1: four taps must land in four components)
  and head-joined (plus `head` = Poly2 minus `RES_MK`, joined by Contact:
  each sense must share a component with its own force) — the strap negative
  control, the misplaced-sense-pad case, and the probe's blind spots (no
  contact-level bridge detection; no four-terminal device compare).
  `docs/cli/extract.md`'s "Drawn resistors" links to it. No CLI, JSON schema
  or deck change; `tests/test_components_kelvin_recipe.py` runs the
  documented commands verbatim so the recipe cannot drift.
