- **`klt render` takes `--lyp <file>` and `--overview-only`** (#9380, 2026-12-07):
  `--lyp` loads a KLayout `.lyp` layer-properties file into the headless
  view with KLayout's own `LayoutView.load_layer_props()`, so fill and frame
  colors, draw order, stipple, transparency and visibility are honored as the
  editor applies them, groups included; layers the file does not mention keep
  KLayout's default style. `--layers` narrows the palette and never widens
  it: a layer the file hides (itself or through a hidden group) is left out
  of `overview.png` and gets no per-layer PNG even when selected, while a
  visible group stays visible when one of its members is selected.
  `--overview-only` writes `overview.png` alone and skips every per-layer
  PNG; the report still lists every layer with its shape count, each
  `rendered: false, path: null`, with `rendered_count: 0`, and stale
  per-layer PNGs from an earlier render into the same directory are removed.
  A missing, unreadable or malformed `.lyp` exits `1` with a path-specific
  error and, like a layout that fails to load, no longer clears the images
  already in the output directory. **Additive — `schema_version`
  unchanged:** neither option adds a JSON field, and calls that omit them
  produce the same report and images as before. Documented in
  [`docs/cli/render.md`](docs/cli/render.md) ("Layer properties").
