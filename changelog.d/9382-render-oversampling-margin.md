- **`klt render` gains `--oversampling {1,2,3,4}` and `--margin-um UM` for crisp,
  framed full-die renders** (#9382; `klt render` `schema_version` unchanged, two
  additive fields): a multi-millimetre die rendered at 1024–2048 px aliased
  sub-micron routes, sealrings and QR/ID structures, and the fitted frame sat
  flush against the die edge. `--oversampling` passes the factor to KLayout's
  `LayoutView.save_image_with_options` for the overview and every per-layer PNG,
  so each output pixel averages more samples; the image stays `--width x
  --height` pixels, and the default `1` is byte-for-byte the image written
  before the flag existed. `4` is accepted even though the Python docstring
  lists 1–3: it renders a distinct image on the pinned klayout. `--margin-um`
  adds the given micrometres on all four sides of the *unpadded* box of the
  chosen path — the `--bbox` request, the non-text geometry box for `--fit
  geometry`, or the rendered cell's own bounding box for `--fit layout` (the
  `--top` cell when given) — before the viewport is padded to the image aspect
  ratio, so an 18 × 21 µm die on a 220 × 150 canvas with `--margin-um 2` renders
  `(−9.33, −2)-(27.33, 23)` instead of `zoom_fit()`'s bordered viewport plus the
  margin (`−10.07` on the left). `0` keeps every path exactly as before. The JSON
  report echoes both as `oversampling` (integer) and `margin_um` (number), the
  text format prints them only when non-default, and `actual_extent` reports the
  margin-expanded viewport. A negative `--margin-um` exits `1`; an `--oversampling`
  outside 1–4 is an argparse usage error (exit `2`). To respect the per-file size
  ratchet, the viewport selection (`set_viewport`, formerly `_set_viewport` in
  `render.py`) and the `FIT_*` constants now live in `klayout_tools.render_fit`.
