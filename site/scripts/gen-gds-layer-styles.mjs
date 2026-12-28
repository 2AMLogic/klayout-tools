#!/usr/bin/env node
/**
 * Regenerates `src/lib/gds/layerStyles.generated.ts` from the 5 open PDKs'
 * KLayout layer-property (`.lyp`) files and deck layer maps (issue #943 / #1284):
 *   - sky130      (ciel/volare `sky130A.lyp`)
 *   - gf180mcu    (ciel/volare `gf180mcu.lyp`)
 *   - ihp-sg13g2  (`src/klayout_tools/render_presets/showcase_ihp-sg13g2.lyp`)
 *   - sg13cmos5l  (5-metal CMOS subset of IHP 130 nm `sg13g2.lyp`)
 *   - asap7       (ASAP7 7 nm DRM 1p7 stream map, `src/klayout_tools/decks/asap7.drc`)
 *
 * Source PDKs are Apache-2.0 / BSD-3-Clause open PDKs — only layer numbers,
 * display colors, and layer names are extracted.
 */
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { homedir } from "node:os";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const OUT_PATH = resolve(HERE, "..", "src", "lib", "gds", "layerStyles.generated.ts");

/** ASAP7 7 nm DRM 1p7 layer palette (BSD-3-Clause, Arizona State University / lambdapdk). */
const ASAP7_ENTRIES = [
  { layer: 1, datatype: 0, fill: "#2f6b55", frame: "#49a07f", name: "WELL" },
  { layer: 1, datatype: 251, fill: "#8d97a5", frame: "#c6cdd6", name: "BOUNDARY" },
  { layer: 2, datatype: 0, fill: "#38b27b", frame: "#5cd99e", name: "FIN" },
  { layer: 3, datatype: 251, fill: "#6b7280", frame: "#9ca3af", name: "CELLBOUND" },
  { layer: 7, datatype: 0, fill: "#e05252", frame: "#ff7373", name: "GATE" },
  { layer: 10, datatype: 0, fill: "#b8860b", frame: "#e6b422", name: "GCUT" },
  { layer: 11, datatype: 0, fill: "#4caf50", frame: "#7ce080", name: "ACTIVE" },
  { layer: 12, datatype: 0, fill: "#2ca58d", frame: "#4fd1b5", name: "NSELECT" },
  { layer: 13, datatype: 0, fill: "#c2649a", frame: "#e88bc0", name: "PSELECT" },
  { layer: 16, datatype: 0, fill: "#d99b26", frame: "#ffc14d", name: "LIG" },
  { layer: 17, datatype: 0, fill: "#c97a2b", frame: "#ffa047", name: "LISD" },
  { layer: 18, datatype: 0, fill: "#e6c229", frame: "#ffe066", name: "V0" },
  { layer: 19, datatype: 0, fill: "#2d7ff9", frame: "#66a3ff", name: "M1" },
  { layer: 19, datatype: 251, fill: "#66a3ff", frame: "#99c2ff", name: "M1.pin" },
  { layer: 20, datatype: 0, fill: "#18bfff", frame: "#66d6ff", name: "M2" },
  { layer: 20, datatype: 251, fill: "#66d6ff", frame: "#99e5ff", name: "M2.pin" },
  { layer: 21, datatype: 0, fill: "#72ddf7", frame: "#b3eeff", name: "V1" },
  { layer: 25, datatype: 0, fill: "#80ed99", frame: "#b8f7c6", name: "V2" },
  { layer: 30, datatype: 0, fill: "#20c997", frame: "#63e6be", name: "M3" },
  { layer: 30, datatype: 251, fill: "#63e6be", frame: "#96f2d7", name: "M3.pin" },
  { layer: 35, datatype: 0, fill: "#ffd166", frame: "#ffe39f", name: "V3" },
  { layer: 40, datatype: 0, fill: "#ffa028", frame: "#ffc069", name: "M4" },
  { layer: 40, datatype: 251, fill: "#ffc069", frame: "#ffd8a8", name: "M4.pin" },
  { layer: 45, datatype: 0, fill: "#ff9f1c", frame: "#ffbf69", name: "V4" },
  { layer: 50, datatype: 0, fill: "#f76707", frame: "#ff922b", name: "M5" },
  { layer: 50, datatype: 251, fill: "#ff922b", frame: "#ffc078", name: "M5.pin" },
  { layer: 55, datatype: 0, fill: "#f06595", frame: "#faa2c1", name: "V5" },
  { layer: 60, datatype: 0, fill: "#d6336c", frame: "#f06595", name: "M6" },
  { layer: 60, datatype: 251, fill: "#f06595", frame: "#faa2c1", name: "M6.pin" },
  { layer: 65, datatype: 0, fill: "#cc5de8", frame: "#e599f7", name: "V6" },
  { layer: 70, datatype: 0, fill: "#9c36b5", frame: "#da77f2", name: "M7" },
  { layer: 70, datatype: 251, fill: "#da77f2", frame: "#eebefa", name: "M7.pin" },
  { layer: 75, datatype: 0, fill: "#845ef7", frame: "#b197fc", name: "V7" },
  { layer: 80, datatype: 0, fill: "#5c7cfa", frame: "#91a7ff", name: "M8" },
  { layer: 80, datatype: 251, fill: "#91a7ff", frame: "#bac8ff", name: "M8.pin" },
  { layer: 85, datatype: 0, fill: "#3ee0e8", frame: "#8cf0f5", name: "V8" },
  { layer: 88, datatype: 0, fill: "#8c9eff", frame: "#b3beff", name: "SDT" },
  { layer: 90, datatype: 0, fill: "#38d9a9", frame: "#96f2d7", name: "M9" },
  { layer: 90, datatype: 251, fill: "#96f2d7", frame: "#c3fae8", name: "M9.pin" },
  { layer: 95, datatype: 0, fill: "#e9ecef", frame: "#ffffff", name: "V9" },
  { layer: 96, datatype: 0, fill: "#ced4da", frame: "#f8f9fa", name: "PAD" },
  { layer: 97, datatype: 0, fill: "#4dabf7", frame: "#74c0fc", name: "SLVT" },
  { layer: 98, datatype: 0, fill: "#69db7c", frame: "#8ce99a", name: "LVT" },
  { layer: 99, datatype: 0, fill: "#adb5bd", frame: "#dee2e6", name: "SRAMDRC" },
  { layer: 100, datatype: 0, fill: "#adb5bd", frame: "#dee2e6", name: "BOUND" },
  { layer: 110, datatype: 0, fill: "#fcc419", frame: "#ffe066", name: "SRAMVT" },
];

/** Finds the PDK's `.lyp` under a ciel (`~/.ciel/ciel`, preferred) or volare (`~/.volare/volare`) install. */
function discoverLyp(pdk, variant, lypName) {
  for (const root of [join(homedir(), ".ciel", "ciel"), join(homedir(), ".volare", "volare")]) {
    const versionsDir = join(root, pdk, "versions");
    if (!existsSync(versionsDir)) continue;
    for (const version of readdirSync(versionsDir).sort()) {
      const candidate = join(versionsDir, version, variant, "libs.tech", "klayout", "tech", lypName);
      if (existsSync(candidate)) return candidate;
    }
  }
  return undefined;
}

/**
 * Extracts `{ layer, datatype, fill, frame, name }` records from a `.lyp`.
 */
function parseLyp(text, { stripRolePrefix = false } = {}) {
  const entries = [];
  const blocks = text.split("<properties>").slice(1);
  for (const block of blocks) {
    const source = /<source>([^<]*)<\/source>/.exec(block)?.[1];
    if (!source) continue;
    const match = /^(?:(\S+)\s+)?(-?\d+)\/(-?\d+)/.exec(source.trim());
    if (!match) continue;
    const fill = /<fill-color>#([0-9a-fA-F]{6})<\/fill-color>/.exec(block)?.[1];
    const frame = /<frame-color>#([0-9a-fA-F]{6})<\/frame-color>/.exec(block)?.[1];
    if (!fill && !frame) continue;
    const rawName = /<name>([^<]*)<\/name>/.exec(block)?.[1] ?? "";
    let name = rawName.split(" - ")[0].trim() || (match[1] ?? "");
    if (stripRolePrefix) {
      name = name.replace(/^[a-z]+:\s*/i, "");
    }
    entries.push({
      layer: Number(match[2]),
      datatype: Number(match[3]),
      fill: `#${(fill ?? frame).toLowerCase()}`,
      frame: `#${(frame ?? fill).toLowerCase()}`,
      name,
    });
  }
  return entries;
}

/** Augment IHP SG13 tables with pin/text datatypes commonly emitted by OpenROAD PnR. */
function withIhpPinTextEntries(entries) {
  const out = [...entries];
  const seen = new Set(entries.map((e) => `${e.layer}/${e.datatype}`));
  const metalByLayer = new Map(
    entries.filter((e) => e.datatype === 0 && /Metal/i.test(e.name)).map((e) => [e.layer, e]),
  );
  for (const [layer, base] of metalByLayer) {
    const stem = base.name.replace(/\.drawing$/, "");
    for (const [dt, suffix] of [
      [2, "pin"],
      [25, "text"],
      [29, "label"],
    ]) {
      const key = `${layer}/${dt}`;
      if (!seen.has(key)) {
        seen.add(key);
        out.push({
          layer,
          datatype: dt,
          fill: base.fill,
          frame: base.frame,
          name: `${stem}.${suffix}`,
        });
      }
    }
  }
  if (!seen.has("189/0")) {
    out.push({ layer: 189, datatype: 0, fill: "#8d97a5", frame: "#c6cdd6", name: "prBoundary.drawing" });
  }
  if (!seen.has("189/4")) {
    out.push({ layer: 189, datatype: 4, fill: "#8d97a5", frame: "#c6cdd6", name: "prBoundary.boundary" });
  }
  return out;
}

function formatSourcePath(p) {
  if (p.startsWith(REPO_ROOT)) {
    return relative(REPO_ROOT, p);
  }
  return p.replace(homedir(), "~");
}

function main() {
  const argv = process.argv.slice(2);
  const externalFamilies = [
    {
      family: "sky130",
      flag: "--sky130",
      discover: () => discoverLyp("sky130", "sky130A", "sky130A.lyp"),
    },
    {
      family: "gf180mcu",
      flag: "--gf180mcu",
      discover: () => discoverLyp("gf180mcu", "gf180mcuD", "gf180mcu.lyp"),
    },
  ];

  const tables = [];
  for (const spec of externalFamilies) {
    const flagIndex = argv.indexOf(spec.flag);
    const path = flagIndex >= 0 ? argv[flagIndex + 1] : spec.discover();
    if (!path || !existsSync(path)) {
      console.error(
        `error: no .lyp found for ${spec.family}. Install the PDK (scripts/fetch-pdks.sh) or pass ${spec.flag} <path>.`,
      );
      process.exit(1);
    }
    const entries = parseLyp(readFileSync(path, "utf8"));
    if (entries.length === 0) {
      console.error(`error: parsed 0 layer entries from ${path}`);
      process.exit(1);
    }
    tables.push({ family: spec.family, source: formatSourcePath(path), entries });
    console.log(`${spec.family}: ${entries.length} layers from ${formatSourcePath(path)}`);
  }

  // ihp-sg13g2 & sg13cmos5l from committed showcase_ihp-sg13g2.lyp
  const ihpLypPath = join(REPO_ROOT, "src", "klayout_tools", "render_presets", "showcase_ihp-sg13g2.lyp");
  const ihpEntries = withIhpPinTextEntries(
    parseLyp(readFileSync(ihpLypPath, "utf8"), { stripRolePrefix: true }),
  );
  tables.push({
    family: "ihp-sg13g2",
    source: formatSourcePath(ihpLypPath),
    entries: ihpEntries,
  });
  console.log(`ihp-sg13g2: ${ihpEntries.length} layers from ${formatSourcePath(ihpLypPath)}`);

  // sg13cmos5l is the 5-metal CMOS subset (excludes TopVia1/TopMetal1/TopVia2/TopMetal2/IND/MIM).
  const sg13cmos5lExcluded = new Set([24, 36, 125, 126, 133, 134]);
  const sg13cmos5lEntries = ihpEntries.filter((e) => !sg13cmos5lExcluded.has(e.layer));
  tables.push({
    family: "sg13cmos5l",
    source: `${formatSourcePath(ihpLypPath)} (5-metal CMOS subset)`,
    entries: sg13cmos5lEntries,
  });
  console.log(`sg13cmos5l: ${sg13cmos5lEntries.length} layers (5-metal CMOS subset)`);

  // asap7 from committed ASAP7 DRM 1p7 stream table (`src/klayout_tools/decks/asap7.drc`).
  tables.push({
    family: "asap7",
    source: "src/klayout_tools/decks/asap7.drc (ASAP7 DRM 1p7 stream map)",
    entries: ASAP7_ENTRIES,
  });
  console.log(`asap7: ${ASAP7_ENTRIES.length} layers from asap7.drc`);

  const lines = [];
  lines.push("/**");
  lines.push(" * GENERATED FILE — do not edit by hand.");
  lines.push(" *");
  lines.push(" * Per-PDK `(layer, datatype) -> display style` tables for the embedded GDS");
  lines.push(" * viewer (issue #943 / #1284), covering all 5 open PDK families:");
  lines.push(" * sky130, gf180mcu, ihp-sg13g2, sg13cmos5l, and asap7.");
  lines.push(" *");
  lines.push(" * Regenerate with `node scripts/gen-gds-layer-styles.mjs` (see that script for");
  lines.push(" * provenance and PDK licensing).");
  lines.push(" *");
  lines.push(" * Sources:");
  for (const table of tables) {
    lines.push(` *   ${table.family}: ${table.source}`);
  }
  lines.push(" */");
  lines.push("");
  lines.push("/** `[layer, datatype, fillColor, frameColor, name]`. */");
  lines.push("export type GeneratedLayerStyle = [number, number, string, string, string];");
  lines.push("");
  for (const table of tables) {
    const constName = `${table.family.toUpperCase().replace(/[^A-Z0-9]/g, "_")}_LAYER_STYLES`;
    lines.push(`export const ${constName}: readonly GeneratedLayerStyle[] = [`);
    for (const entry of table.entries) {
      lines.push(
        `  [${entry.layer}, ${entry.datatype}, ${JSON.stringify(entry.fill)}, ${JSON.stringify(entry.frame)}, ${JSON.stringify(entry.name)}],`,
      );
    }
    lines.push("];");
    lines.push("");
  }
  lines.push("export const GENERATED_LAYER_STYLES: Record<string, readonly GeneratedLayerStyle[]> = {");
  for (const table of tables) {
    const constName = `${table.family.toUpperCase().replace(/[^A-Z0-9]/g, "_")}_LAYER_STYLES`;
    lines.push(`  ${JSON.stringify(table.family)}: ${constName},`);
  }
  lines.push("};");
  lines.push("");

  mkdirSync(dirname(OUT_PATH), { recursive: true });
  writeFileSync(OUT_PATH, lines.join("\n"), "utf8");
  console.log(`wrote ${OUT_PATH}`);
}

main();
