import type { Layout, LayoutStatus } from "@/data/types";

/**
 * Gallery grouping, sorting, and curated flagship selection helpers for
 * `IndexPage` (issue #4642 + Silicon Signoff Bench upgrade).
 */

export type PdkFilter = "all" | string;
export type StatusFilter = "all" | "layout" | "partial" | "in-design" | "no-artifacts";

/** Display order for known PDK families; unknown ones sort after, by name. */
const PDK_ORDER = ["sky130", "gf180mcu", "sg13g2", "sg13cmos5l", "asap7", "gf12"];

/** True when a block carries at least one staged layout render image. */
export function hasRender(l: Layout): boolean {
  return l.renders !== undefined && Object.keys(l.renders).length > 0;
}

export interface FeaturedDieSpec {
  slug: string;
  headline: string;
  nodeBadge: string;
}

/** Curated flagship routed dies & macros highlighted above the full die wall. */
export const FEATURED_DIE_SPECS: readonly FeaturedDieSpec[] = [
  {
    slug: "asap7-riscv-core",
    headline: "7 nm RV32IMC Core · 421k instances",
    nodeBadge: "ASAP7 7 nm",
  },
  {
    slug: "sky130-sigma-delta-adc",
    headline: "Mixed-Signal ΔΣ Modulator & Decimator · 67.3k instances",
    nodeBadge: "Sky130 130 nm",
  },
  {
    slug: "asap7-ucie-phy",
    headline: "Die-to-Die UCIe PHY Adapter · 52.7k instances",
    nodeBadge: "ASAP7 7 nm",
  },
  {
    slug: "sg13cmos5l-protocol-emulator",
    headline: "Multi-Bus Protocol Emulator SoC · 39.5k instances",
    nodeBadge: "IHP 130 nm CMOS",
  },
  {
    slug: "gf180-efuse-otp",
    headline: "Non-Volatile eFuse OTP Macro · 1,085 cells · 47 layers",
    nodeBadge: "GF180MCU 180 nm",
  },
  {
    slug: "sg13g2-lc-pll",
    headline: "62-Layer SiGe BiCMOS LC-Tank PLL",
    nodeBadge: "IHP SG13G2 SiGe",
  },
  {
    slug: "sky130-bandgap",
    headline: "Analog Bandgap Reference · Schematic + 3D FEM + 31 PVT Corners",
    nodeBadge: "Sky130 130 nm",
  },
  {
    slug: "gf180-bandgap",
    headline: "180 nm Bandgap Reference · Schematic + 3D FEM + PVT",
    nodeBadge: "GF180MCU 180 nm",
  },
];

const STATUS_SORT_RANK: Record<LayoutStatus, number> = {
  ok: 0,
  partial: 1,
  "in design — simulation evidence": 2,
  no_artifacts: 3,
};

function evidenceDepth(l: Layout): number {
  return (
    (l.em_export_file ? 2 : 0) +
    (l.schematic ? 1 : 0) +
    (l.signals ? 1 : 0) +
    (l.drc ? 1 : 0) +
    (l.spec_summary ? 1 : 0)
  );
}

/**
 * Sort populated `"ok"` layouts ahead of partial / pre-layout stubs, and
 * rank populated layouts by physical complexity (`instance_count`,
 * `cell_count`, `layer_count`) and verification evidence descending instead of
 * raw alphabetical slug order.
 */
export function sortLayoutsForGallery(layouts: readonly Layout[]): Layout[] {
  return [...layouts].sort((a, b) => {
    const statusDiff = STATUS_SORT_RANK[a.status] - STATUS_SORT_RANK[b.status];
    if (statusDiff !== 0) return statusDiff;

    const aHasOverview = Boolean(a.renders?.overview) ? 1 : 0;
    const bHasOverview = Boolean(b.renders?.overview) ? 1 : 0;
    if (aHasOverview !== bHasOverview) return bHasOverview - aHasOverview;

    const aInst = a.instance_count ?? -1;
    const bInst = b.instance_count ?? -1;
    if (aInst !== bInst) return bInst - aInst;

    const aCells = a.cell_count ?? -1;
    const bCells = b.cell_count ?? -1;
    if (aCells !== bCells) return bCells - aCells;

    const aLayers = a.layer_count ?? -1;
    const bLayers = b.layer_count ?? -1;
    if (aLayers !== bLayers) return bLayers - aLayers;

    const evDiff = evidenceDepth(b) - evidenceDepth(a);
    if (evDiff !== 0) return evDiff;

    return a.slug.localeCompare(b.slug);
  });
}

export function selectFeaturedLayouts(
  layouts: readonly Layout[],
): { layout: Layout; spec: FeaturedDieSpec }[] {
  const bySlug = new Map(layouts.map((l) => [l.slug, l]));
  const out: { layout: Layout; spec: FeaturedDieSpec }[] = [];
  for (const spec of FEATURED_DIE_SPECS) {
    const found = bySlug.get(spec.slug);
    if (found && found.status === "ok") {
      out.push({ layout: found, spec });
    }
  }
  return out;
}

/**
 * `layout.pdk` when present (issue #1285), else the `<pdk>-<name>` slug
 * prefix (canary repos) or `<pdk>_fd_sc_...` prefix (corpus cells); `undefined`
 * when neither says. `sg13cmos5l` and `asap7` have no `layout.pdk` in ingested
 * cards and rely on the slug.
 */
export function pdkOf(l: Layout): string | undefined {
  if (l.pdk) return l.pdk;
  const m = /^(gf180mcu|gf180|gf12|sky130|sg13cmos5l|sg13g2|asap7)[-_]/.exec(l.slug);
  if (!m) return undefined;
  return m[1] === "gf180" ? "gf180mcu" : m[1];
}

/** Canary blocks carry `source` provenance (ingest pipeline); corpus cells do not. */
export function isCanary(l: Layout): boolean {
  return l.source !== undefined;
}

export function statusGroup(l: Layout): Exclude<StatusFilter, "all"> {
  if (l.status === "partial") return "partial";
  if (l.status === "no_artifacts") return "no-artifacts";
  if (l.status === "in design — simulation evidence") return "in-design";
  return "layout";
}

/** PDK families present among `layouts`, in display order. */
export function pdksIn(layouts: Layout[]): string[] {
  const set = new Set<string>();
  for (const l of layouts) {
    const p = pdkOf(l);
    if (p) set.add(p);
  }
  const rank = (p: string) => {
    const i = PDK_ORDER.indexOf(p);
    return i === -1 ? PDK_ORDER.length : i;
  };
  return [...set].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

export function filterLayouts(
  layouts: Layout[],
  pdk: PdkFilter,
  status: StatusFilter,
): Layout[] {
  const filtered = layouts.filter(
    (l) =>
      (pdk === "all" || pdkOf(l) === pdk) &&
      (status === "all" || statusGroup(l) === status),
  );
  return sortLayoutsForGallery(filtered);
}
