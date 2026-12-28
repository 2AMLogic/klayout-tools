import { describe, expect, it } from "vitest";
import type { Layout } from "@/data/types";
import { filterLayouts, selectFeaturedLayouts, sortLayoutsForGallery } from "./gallery";

const mk = (slug: string, extra: Partial<Layout> = {}): Layout => ({
  schema_version: 1,
  generated_at: "2026-12-08T00:00:00Z",
  slug,
  name: slug,
  status: "ok",
  ...extra,
});

describe("sortLayoutsForGallery", () => {
  it("ranks populated ok blocks by instance/cell complexity ahead of alphabetical pre-layout placeholders", () => {
    const input = [
      mk("asap7-npu", { status: "in design — simulation evidence" }),
      mk("gf180-efuse-otp", {
        status: "ok",
        renders: { overview: "renders/overview.png" },
        instance_count: 14529,
        cell_count: 1085,
        layer_count: 47,
      }),
      mk("asap7-riscv-core", {
        status: "ok",
        renders: { overview: "renders/overview.png" },
        instance_count: 421430,
        cell_count: 211,
        layer_count: 33,
      }),
      mk("sky130-sigma-delta-adc", {
        status: "ok",
        renders: { overview: "renders/overview.png" },
        instance_count: 67284,
        cell_count: 118,
        layer_count: 37,
      }),
      mk("sky130-ota-5t", { status: "no_artifacts" }),
    ];

    expect(sortLayoutsForGallery(input).map((l) => l.slug)).toEqual([
      "asap7-riscv-core",
      "sky130-sigma-delta-adc",
      "gf180-efuse-otp",
      "asap7-npu",
      "sky130-ota-5t",
    ]);
  });

  it("applies complexity sorting inside filterLayouts", () => {
    const input = [
      mk("sky130-adpll", { status: "in design — simulation evidence", pdk: "sky130" }),
      mk("sky130-bandgap", {
        status: "ok",
        pdk: "sky130",
        renders: { overview: "renders/overview.png" },
        instance_count: 36,
        cell_count: 37,
      }),
      mk("sky130-sigma-delta-adc", {
        status: "ok",
        pdk: "sky130",
        renders: { overview: "renders/overview.png" },
        instance_count: 67284,
        cell_count: 118,
      }),
    ];

    expect(filterLayouts(input, "sky130", "all").map((l) => l.slug)).toEqual([
      "sky130-sigma-delta-adc",
      "sky130-bandgap",
      "sky130-adpll",
    ]);
  });
});

describe("selectFeaturedLayouts", () => {
  it("returns curated flagship dies in featured order and omits non-ok blocks", () => {
    const input = [
      mk("sky130-bandgap", { status: "ok", instance_count: 36 }),
      mk("asap7-riscv-core", { status: "ok", instance_count: 421430 }),
      mk("sg13g2-lc-pll", { status: "in design — simulation evidence" }),
    ];

    expect(selectFeaturedLayouts(input).map((item) => item.layout.slug)).toEqual([
      "asap7-riscv-core",
      "sky130-bandgap",
    ]);
  });
});
