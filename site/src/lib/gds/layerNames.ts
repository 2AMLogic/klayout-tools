/**
 * Layer identity helpers that carry no PDK color data (issue #943 / #1284).
 *
 * Deliberately separate from `layerStyle.ts`: the detail page itself needs
 * `PdkFamily` and `layerNamesFromRenders()` at first paint, while the
 * generated PDK color tables (~35 KB) must stay inside the viewer's lazy
 * chunk. Importing them from one module would drag those tables into the
 * page's initial bundle.
 */

/** Open-PDK families the gallery and client-side GDS inspector style layers for. */
export type PdkFamily = "sky130" | "gf180mcu" | "ihp-sg13g2" | "sg13cmos5l" | "asap7";

export const ALL_PDK_FAMILIES: readonly PdkFamily[] = [
  "sky130",
  "gf180mcu",
  "ihp-sg13g2",
  "sg13cmos5l",
  "asap7",
];

export const PDK_FAMILY_LABELS: Record<PdkFamily, string> = {
  sky130: "SkyWater Sky130",
  gf180mcu: "GF180MCU",
  "ihp-sg13g2": "IHP SG13G2 (SiGe)",
  sg13cmos5l: "IHP SG13CMOS5L",
  asap7: "ASAP7 (7 nm)",
};

const PDK_FAMILY_BY_LAYOUT_PDK: Record<string, PdkFamily> = {
  sky130: "sky130",
  sky130A: "sky130",
  sky130B: "sky130",
  gf180mcu: "gf180mcu",
  gf180mcuD: "gf180mcu",
  sg13g2: "ihp-sg13g2",
  "ihp-sg13g2": "ihp-sg13g2",
  sg13cmos5l: "sg13cmos5l",
  asap7: "asap7",
};

/** Infers a block or file's PDK family from its slug / filename prefix. */
export function inferPdkFamilyFromName(nameOrSlug: string): PdkFamily | undefined {
  const lower = nameOrSlug.toLowerCase();
  if (lower.startsWith("gf180mcu_") || lower.startsWith("gf180-") || lower.includes("gf180")) {
    return "gf180mcu";
  }
  if (lower.startsWith("sky130")) return "sky130";
  if (lower.startsWith("sg13cmos5l-") || lower.includes("sg13cmos5l")) return "sg13cmos5l";
  if (lower.startsWith("sg13g2-") || lower.includes("sg13g2")) return "ihp-sg13g2";
  if (lower.startsWith("asap7-") || lower.startsWith("asap7")) return "asap7";
  return undefined;
}

/**
 * Resolves a block's `GdsViewer` `pdkFamily` prop (issues #1060, #943, #1285).
 *
 * `layoutPdk` wins whenever present and recognized, falling back to the slug
 * prefix heuristic. Logs a warning when `layoutPdk` is unrecognized or when
 * neither yields a known PDK family.
 */
export function resolveViewerPdkFamily(
  slug: string,
  layoutPdk?: string,
  options?: { quiet?: boolean },
): PdkFamily | undefined {
  const explicitFamily =
    layoutPdk !== undefined ? PDK_FAMILY_BY_LAYOUT_PDK[layoutPdk] : undefined;
  if (layoutPdk !== undefined && !explicitFamily && !options?.quiet) {
    console.warn(
      `resolveViewerPdkFamily: unrecognized layout.json pdk "${layoutPdk}" for slug "${slug}" -- falling back to the slug heuristic.`,
    );
  }

  let slugFamily: PdkFamily | undefined;
  if (slug.startsWith("gf180mcu_") || slug.startsWith("gf180-")) slugFamily = "gf180mcu";
  else if (slug.startsWith("sky130")) slugFamily = "sky130";
  else if (slug.startsWith("sg13cmos5l-")) slugFamily = "sg13cmos5l";
  else if (slug.startsWith("sg13g2-")) slugFamily = "ihp-sg13g2";
  else if (slug.startsWith("asap7-")) slugFamily = "asap7";

  const family = explicitFamily ?? slugFamily;
  if (!family && !options?.quiet) {
    console.warn(
      `resolveViewerPdkFamily: could not infer a PDK family for slug "${slug}" -- the viewer will color layers by a generated fallback palette instead of guessing wrong.`,
    );
  }
  return family;
}

/**
 * Infers a PDK family from the `(layer/datatype)` keys present in an uploaded
 * `.gds` file when its filename carries no PDK prefix.
 */
export function detectPdkFamilyFromLayers(layerKeys: readonly string[]): PdkFamily | undefined {
  const set = new Set(layerKeys);
  if (set.has("67/20") || (set.has("68/20") && set.has("65/20"))) return "sky130";
  if (set.has("2/0") && set.has("19/0") && set.has("20/0")) return "asap7";
  if (set.has("34/0") && (set.has("22/0") || set.has("36/0"))) return "gf180mcu";
  if (set.has("8/0") && (set.has("126/0") || set.has("134/0"))) return "ihp-sg13g2";
  if (set.has("8/0") && set.has("10/0") && set.has("30/0")) return "sg13cmos5l";
  return undefined;
}

/**
 * Derives `{ "<layer>/<datatype>": "<name>" }` from a block's `renders` map.
 *
 * The pipeline keys per-layer renders by PDK layer name and stores them at
 * `renders/<layer>_<datatype>.png` (see `scripts/_gallery_common.py`), so
 * the file name carries the numbers and the key carries the name — which is
 * exactly the mapping the viewer's layer list wants, per block, with no PDK
 * guess involved. Synthetic ids (`overview`, `center_crop`) and the
 * `layer_<n>_<n>` numeric fallback keys contribute nothing and are skipped.
 */
export function layerNamesFromRenders(
  renders: Record<string, string> | undefined,
): Record<string, string> {
  const out: Record<string, string> = {};
  if (!renders) return out;
  for (const [name, path] of Object.entries(renders)) {
    if (name === "overview" || name === "center_crop") continue;
    if (/^layer_-?\d+_-?\d+$/.test(name)) continue;
    const match = /(-?\d+)_(-?\d+)\.png$/.exec(path);
    if (!match) continue;
    out[`${Number(match[1])}/${Number(match[2])}`] = name;
  }
  return out;
}
