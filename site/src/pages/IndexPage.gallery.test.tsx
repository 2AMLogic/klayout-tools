// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { IndexPage } from "./IndexPage";
import type { Layout } from "@/data/types";

vi.mock("@/components/LayoutCard", () => ({
  LayoutCard: ({ layout }: { layout: Layout }) => <div data-testid="card">{layout.slug}</div>,
}));

const src = { repo: "2AMLogic/x", ref: "r", path: "." };
const mk = (slug: string, extra: Partial<Layout> = {}): Layout =>
  ({ schema_version: 1, generated_at: "t", slug, name: slug, status: "ok", ...extra }) as Layout;

const layouts = [
  mk("sky130-a", {
    source: src,
    pdk: "sky130",
    renders: { overview: "renders/overview.png" },
  }),
  mk("gf180-b", {
    source: src,
    status: "partial",
    renders: { overview: "renders/overview.png" },
  }),
  mk("asap7-c", {
    source: src,
    status: "in design — simulation evidence",
  }),
  mk("gf12-d", {
    source: src,
    status: "in design — simulation evidence",
  }),
  mk("sky130_fd_sc_hd__inv_1", {
    renders: { overview: "renders/overview.png" },
  }),
];

afterEach(cleanup);

describe("IndexPage gallery filters & rendered-silicon default", () => {
  it("shows rendered canaries as cards, tucks unrendered blocks into a compact drawer, and moves corpus cells to a footnote", () => {
    render(<IndexPage layouts={layouts} />);
    expect(screen.getAllByTestId("card").map((c) => c.textContent)).toEqual([
      "sky130-a",
      "gf180-b",
    ]);
    const drawer = screen.getByTestId("unrendered-blocks-drawer");
    expect(within(drawer).getByText("asap7-c")).toBeInTheDocument();
    expect(within(drawer).getByText("gf12-d")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Test corpus" })).toBeTruthy();
  });

  it("filters rendered dies and unrendered blocks by PDK (including slug-derived asap7 and gf12)", () => {
    render(<IndexPage layouts={layouts} />);
    fireEvent.click(screen.getByRole("button", { name: "sky130" }));
    expect(screen.getAllByTestId("card").map((c) => c.textContent)).toEqual(["sky130-a"]);
    expect(screen.queryByTestId("unrendered-blocks-drawer")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "gf12" }));
    expect(screen.queryAllByTestId("card")).toHaveLength(0);
    const drawer = screen.getByTestId("unrendered-blocks-drawer");
    expect(within(drawer).getByText("gf12-d")).toBeInTheDocument();
  });
});
