// @vitest-environment jsdom
/**
 * Behavior tests for `DetailPage`'s Downloads section and embedded GDS
 * viewer overlay (issue #943), which supersedes the "View in browser" link
 * added in issue #249: a link that navigated away to a third-party hosted
 * viewer in a new tab is now a same-page overlay (`GdsViewer`) opened by
 * clicking either a render thumbnail or the Downloads section's "View in
 * browser" button -- both gated on the exact same condition as the existing
 * raw-file download link (`layout.downloadable === true &&
 * layout.layout_file !== undefined`).
 *
 * The overlay's renderer (`GdsCanvas`, issue #1284) is stubbed here so these
 * page-level tests assert what the page hands it -- the same-origin file
 * URL, the derived PDK family, and the block's own layer names -- rather
 * than re-testing rendering; `GdsCanvas.test.tsx` covers the real renderer
 * against real GDS bytes.
 *
 * Also covers per-PDK-family derivation (issue #1060): the viewer used to
 * hardcode `sky130A` for every block, which gave gf180mcu blocks the wrong
 * layer colors entirely.
 *
 * Also covers the Signals section's canary-block degradation (issue #653):
 * when `layout.signals` carries corners with no `waveform` artifact (e.g.
 * the sky130-bandgap/gf180-bandgap canary blocks), the page must render the
 * static measurements table `WaveformViewer` falls back to, not a
 * corner-toggle fieldset wired to a plot that can never draw.
 * Also covers the inline workbench's stream-size gate (issue #11073): the
 * canvas mounts on arrival only for streams at or under
 * `INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES`; larger or unknown-size streams
 * render a click-to-load button, with server and client agreeing on that
 * state so hydration never mismatches.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, type ReactElement } from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { DetailPage, INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES } from "./DetailPage";
import { App } from "@/App";
import type { Layout, LayoutSignals } from "@/data/types";

vi.mock("@/components/layout/GdsCanvas", () => ({
  default: ({
    fileUrl,
    displayName,
    pdkFamily,
    layerNames,
  }: {
    fileUrl: string;
    displayName: string;
    pdkFamily?: string;
    layerNames?: Record<string, string>;
  }) => (
    <div
      data-testid="gds-canvas-stub"
      data-file-url={fileUrl}
      data-display-name={displayName}
      data-pdk-family={pdkFamily ?? ""}
      data-layer-names={JSON.stringify(layerNames ?? {})}
    />
  ),
}));

afterEach(cleanup);

/** Minimal valid `Layout` record; individual tests override fields. */
function makeLayout(overrides: Partial<Layout> = {}): Layout {
  return {
    schema_version: 1,
    generated_at: "2026-07-31T00:00:00Z",
    slug: "sky130_fd_sc_hd__buf_4",
    name: "buf_4",
    status: "ok",
    ...overrides,
  };
}

/** Opens the overlay from the Downloads section and returns the renderer stub. */
async function openViewerFromDownloads(): Promise<HTMLElement> {
  fireEvent.click(screen.getByRole("button", { name: "View in browser" }));
  const dialog = screen.getByRole("dialog");
  return within(dialog).findByTestId("gds-canvas-stub");
}

describe("DetailPage GdsViewer overlay (issue #943)", () => {
  it("embeds the live GDS workbench inline at the top when downloadable with a layout_file", async () => {
    const { container } = render(
      <DetailPage
        layout={makeLayout({
          downloadable: true,
          layout_file: "buf_4.gds",
          layout_file_bytes: 72 * 1024,
          status: "in design — simulation evidence",
        })}
      />,
    );

    const inlineSection = screen.getByTestId("detail-inline-gds");
    const inlineCanvas = await within(inlineSection).findByTestId("gds-canvas-stub");
    expect(inlineCanvas).toHaveAttribute(
      "data-file-url",
      "/blocks/sky130_fd_sc_hd__buf_4/buf_4.gds",
    );
    expect(container.textContent).not.toContain("\u2014");
  });

  it("renders the download link and a 'View in browser' button that opens the embedded viewer when downloadable with a layout_file", async () => {
    render(
      <DetailPage
        layout={makeLayout({ downloadable: true, layout_file: "buf_4.gds" })}
      />,
    );

    const downloadLink = screen.getByRole("link", { name: "Layout (buf_4.gds)" });
    expect(downloadLink).toHaveAttribute(
      "href",
      "/blocks/sky130_fd_sc_hd__buf_4/buf_4.gds",
    );

    // No overlay until the entry point is clicked -- never rendered eagerly.
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    const canvas = await openViewerFromDownloads();
    expect(
      screen.getByRole("dialog", { name: /Interactive GDS viewer for/ }),
    ).toBeInTheDocument();
    // Same-origin, root-relative: the renderer fetches and draws the file
    // itself, so it must resolve against whatever origin serves the page
    // (issue #1284) rather than a hardcoded production origin.
    expect(canvas).toHaveAttribute("data-file-url", "/blocks/sky130_fd_sc_hd__buf_4/buf_4.gds");
    expect(canvas).toHaveAttribute("data-pdk-family", "sky130");
  });

  it("closes the overlay via the Close button", () => {
    render(
      <DetailPage layout={makeLayout({ downloadable: true, layout_file: "buf_4.gds" })} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "View in browser" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("closes the overlay on Escape", () => {
    render(
      <DetailPage layout={makeLayout({ downloadable: true, layout_file: "buf_4.gds" })} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "View in browser" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens the same overlay by clicking a render thumbnail", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          downloadable: true,
          layout_file: "buf_4.gds",
          renders: { overview: "renders/overview.png" },
        })}
      />,
    );

    expect(
      screen.getByText("Click a render to open an interactive, pan/zoom viewer of the actual GDS."),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "Open interactive viewer for the overview render of buf_4" }),
    );

    const canvas = await within(screen.getByRole("dialog")).findByTestId("gds-canvas-stub");
    expect(canvas).toHaveAttribute("data-file-url", "/blocks/sky130_fd_sc_hd__buf_4/buf_4.gds");
  });

  it("passes the block's own per-layer render names through to the viewer", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "gf180-bandgap",
          name: "gf180 Bandgap",
          downloadable: true,
          layout_file: "bandgap_top.gds",
          renders: {
            overview: "renders/overview.png",
            Nwell: "renders/21_0.png",
            Metal1: "renders/34_0.png",
            layer_49_0: "renders/49_0.png",
          },
        })}
      />,
    );

    const canvas = await openViewerFromDownloads();
    expect(JSON.parse(canvas.getAttribute("data-layer-names") ?? "{}")).toEqual({
      "21/0": "Nwell",
      "34/0": "Metal1",
    });
  });

  it("render thumbnails are not clickable (no button role, no hint text) when the block has no downloadable layout file", () => {
    render(
      <DetailPage
        layout={makeLayout({
          renders: { overview: "renders/overview.png" },
        })}
      />,
    );

    expect(
      screen.queryByText(/Click a render to open an interactive/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Open interactive viewer/ }),
    ).not.toBeInTheDocument();
  });

  it("omits the 'View in browser' button when downloadable is true but layout_file is absent", () => {
    render(<DetailPage layout={makeLayout({ downloadable: true, layout_file: undefined })} />);

    expect(screen.queryByRole("button", { name: "View in browser" })).not.toBeInTheDocument();
    expect(screen.getByText("No download available.")).toBeInTheDocument();
  });

  it("omits the 'View in browser' button when downloadable is false", () => {
    render(
      <DetailPage
        layout={makeLayout({ downloadable: false, layout_file: "buf_4.gds" })}
      />,
    );

    expect(screen.queryByRole("button", { name: "View in browser" })).not.toBeInTheDocument();
    expect(screen.getByText("No download available.")).toBeInTheDocument();
  });

  it("omits the 'View in browser' button when downloadable/layout_file are both absent (no_artifacts)", () => {
    render(<DetailPage layout={makeLayout({ status: "no_artifacts" })} />);

    expect(screen.queryByRole("button", { name: "View in browser" })).not.toBeInTheDocument();
    expect(screen.getByText("No download available.")).toBeInTheDocument();
  });
});

describe("DetailPage inline workbench stream-size gate (issue #11073)", () => {
  const downloadable = {
    slug: "gf180-efuse-otp",
    name: "Efuse OTP",
    downloadable: true,
    layout_file: "die_top.gds",
  } as const;
  const efuseBytes = 18_466_594;
  const efuseUrl = "/blocks/gf180-efuse-otp/die_top.gds";

  /** Hydrates `serverHtml` in place and returns React's recoverable errors. */
  async function hydrationErrors(element: ReactElement, serverHtml: string): Promise<unknown[]> {
    const container = document.createElement("div");
    container.innerHTML = serverHtml;
    document.body.appendChild(container);
    const errors: unknown[] = [];
    let root: Root | undefined;
    await act(async () => {
      root = hydrateRoot(container, element, {
        onRecoverableError: (error) => errors.push(error),
      });
    });
    await act(async () => root?.unmount());
    container.remove();
    return errors;
  }

  it("makes no request for a stream over the threshold until the visitor asks", async () => {
    render(<DetailPage layout={makeLayout({ ...downloadable, layout_file_bytes: efuseBytes })} />);

    const inlineSection = screen.getByTestId("detail-inline-gds");
    // `GdsCanvas` owns the fetch, so an unmounted canvas is an unrequested stream.
    expect(screen.queryByTestId("gds-canvas-stub")).not.toBeInTheDocument();

    const loadButton = within(inlineSection).getByRole("button", { name: "Load 17.6 MiB stream" });
    fireEvent.click(loadButton);

    const canvas = await within(inlineSection).findByTestId("gds-canvas-stub");
    expect(canvas).toHaveAttribute("data-file-url", efuseUrl);
    expect(within(inlineSection).queryByRole("button", { name: /^Load / })).not.toBeInTheDocument();
  });

  it("auto-loads a stream exactly at the threshold, but not one byte over", async () => {
    const atThreshold = render(
      <DetailPage
        layout={makeLayout({ ...downloadable, layout_file_bytes: INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES })}
      />,
    );
    expect(
      await within(atThreshold.container).findByTestId("gds-canvas-stub"),
    ).toHaveAttribute("data-file-url", efuseUrl);
    expect(screen.queryByRole("button", { name: /^Load / })).not.toBeInTheDocument();
    atThreshold.unmount();

    render(
      <DetailPage
        layout={makeLayout({
          ...downloadable,
          layout_file_bytes: INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES + 1,
        })}
      />,
    );
    expect(screen.getByRole("button", { name: "Load 2.0 MiB stream" })).toBeInTheDocument();
    expect(screen.queryByTestId("gds-canvas-stub")).not.toBeInTheDocument();
  });

  it("shows a load button without a size, and no canvas, when the stream size is unknown", async () => {
    render(<DetailPage layout={makeLayout({ ...downloadable })} />);

    const inlineSection = screen.getByTestId("detail-inline-gds");
    expect(screen.queryByTestId("gds-canvas-stub")).not.toBeInTheDocument();

    const loadButton = within(inlineSection).getByRole("button", { name: "Load GDS stream" });
    expect(loadButton).not.toHaveTextContent("MiB");

    fireEvent.click(loadButton);
    expect(await within(inlineSection).findByTestId("gds-canvas-stub")).toHaveAttribute(
      "data-file-url",
      efuseUrl,
    );
  });

  it("keeps both download links and every fullscreen viewer entry working on a gated page", async () => {
    render(<DetailPage layout={makeLayout({ ...downloadable, layout_file_bytes: efuseBytes })} />);

    expect(screen.getByRole("link", { name: "Download .gds" })).toHaveAttribute("href", efuseUrl);
    expect(screen.getByRole("link", { name: "Layout (die_top.gds)" })).toHaveAttribute(
      "href",
      efuseUrl,
    );

    for (const entry of ["Fullscreen GDS viewer", "Expand fullscreen", "View in browser"]) {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: entry }));
      expect(
        await within(screen.getByRole("dialog")).findByTestId("gds-canvas-stub"),
      ).toHaveAttribute("data-file-url", efuseUrl);
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    }

    // Opening the overlay never also loads the inline workbench.
    expect(
      within(screen.getByTestId("detail-inline-gds")).queryByTestId("gds-canvas-stub"),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load 17.6 MiB stream" })).toBeInTheDocument();
  });

  it("renders the same gate state on the server and the client (no hydration mismatch)", async () => {
    const cases: ReadonlyArray<[Partial<Layout>, boolean]> = [
      [{ layout_file_bytes: efuseBytes }, true],
      [{ layout_file_bytes: INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES }, false],
      [{}, true],
    ];

    for (const [overrides, expectLoadButton] of cases) {
      const layout = makeLayout({ ...downloadable, ...overrides });
      const serverHtml = renderToString(<DetailPage layout={layout} />);
      expect(serverHtml.includes(">Load ")).toBe(expectLoadButton);
      expect(serverHtml).not.toContain("gds-canvas-stub");

      expect(await hydrationErrors(<DetailPage layout={layout} />, serverHtml)).toEqual([]);
    }
  });
});

describe("DetailPage GdsViewer PDK family derivation (issue #1060, carried forward by #943)", () => {
  it("styles a gf180mcu std-cell slug with the gf180mcu palette", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "gf180mcu_fd_sc_mcu9t5v0__and2_1",
          name: "and2_1",
          downloadable: true,
          layout_file: "and2_1.gds",
        })}
      />,
    );

    const canvas = await openViewerFromDownloads();
    expect(canvas).toHaveAttribute(
      "data-file-url",
      "/blocks/gf180mcu_fd_sc_mcu9t5v0__and2_1/and2_1.gds",
    );
    expect(canvas).toHaveAttribute("data-pdk-family", "gf180mcu");
  });

  it("styles the gf180-bandgap slug with the gf180mcu palette", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "gf180-bandgap",
          name: "gf180 Bandgap",
          downloadable: true,
          layout_file: "layout.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "gf180mcu");
  });

  it("styles a sky130 slug with the sky130 palette", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "sky130_fd_sc_hd__nand2_2",
          downloadable: true,
          layout_file: "nand2_2.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "sky130");
  });

  it("styles an sg13g2 slug with the ihp-sg13g2 palette", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "sg13g2-inv",
          downloadable: true,
          layout_file: "layout.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "ihp-sg13g2");
  });

  it("prefers layout.pdk over the slug heuristic (issue #1285)", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          // Slug says sky130; the explicit field says otherwise and wins.
          slug: "sky130_fd_sc_hd__buf_4",
          pdk: "gf180mcu",
          downloadable: true,
          layout_file: "buf_4.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "gf180mcu");
  });

  it("maps layout.pdk=sg13g2 onto the viewer's ihp-sg13g2 family (issue #1285)", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "some-future-pdk-block",
          pdk: "sg13g2",
          downloadable: true,
          layout_file: "layout.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "ihp-sg13g2");
  });

  it("falls back to the slug heuristic when layout.pdk is absent (issue #1285)", async () => {
    render(
      <DetailPage
        layout={makeLayout({
          slug: "gf180mcu_fd_sc_mcu9t5v0__and2_1",
          pdk: undefined,
          downloadable: true,
          layout_file: "and2_1.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "gf180mcu");
  });

  it("falls back to the slug heuristic (and warns) for an unrecognized layout.pdk value (issue #1285)", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

    render(
      <DetailPage
        layout={makeLayout({
          slug: "sky130_fd_sc_hd__buf_4",
          pdk: "not-a-real-pdk",
          downloadable: true,
          layout_file: "buf_4.gds",
        })}
      />,
    );

    expect(await openViewerFromDownloads()).toHaveAttribute("data-pdk-family", "sky130");
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining("not-a-real-pdk"));

    warnSpy.mockRestore();
  });

  it("passes no PDK family (rather than defaulting to sky130) and logs a warning for an unrecognized slug prefix", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

    render(
      <DetailPage
        layout={makeLayout({
          slug: "some-future-pdk-block",
          downloadable: true,
          layout_file: "layout.gds",
        })}
      />,
    );

    const canvas = await openViewerFromDownloads();
    expect(canvas).toHaveAttribute("data-pdk-family", "");
    expect(canvas).toHaveAttribute("data-file-url", "/blocks/some-future-pdk-block/layout.gds");
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining("some-future-pdk-block"));

    warnSpy.mockRestore();
  });
});

describe("DetailPage Signals section (issue #653)", () => {
  // Shaped like a canary block's `signals`: real per-corner measurement
  // data, but no corner carries a `waveform` artifact (no `signals/`
  // directory staged for these blocks at all).
  const noTraceSignals: LayoutSignals = {
    schema_version: 1,
    engine: "ngspice",
    engine_version: "46",
    status: "pass",
    corner_count: 1,
    default_corner_id: "tt/3.300V/27C",
    passed: 1,
    failed: 0,
    errored: 0,
    measurements: [],
    corners: [
      {
        corner_id: "tt/3.300V/27C",
        process: "tt",
        supply_v: { vdd: 3.3 },
        temperature_c: 27,
        status: "pass",
        runtime_s: 1.2,
        measurements: [{ name: "vref", value: 1.2, unit: "V", status: "pass", margin: 0.02 }],
        diagnostics: [],
      },
    ],
  };

  it("renders the static measurements table, not a corner-toggle + plot, for a bandgap-style canary block", () => {
    render(
      <DetailPage layout={makeLayout({ slug: "sky130-bandgap", signals: noTraceSignals })} />,
    );

    expect(screen.getByRole("heading", { name: "Signals" })).toBeInTheDocument();
    expect(screen.queryByLabelText(/Toggle corner/)).not.toBeInTheDocument();
    expect(screen.queryByTestId("waveform-plot")).not.toBeInTheDocument();
    expect(screen.getByTestId("signals-measurements-table")).toBeInTheDocument();
    expect(screen.getByText("tt/3.300V/27C")).toBeInTheDocument();
  });

  it("omits the Signals section entirely when layout.signals is absent", () => {
    render(<DetailPage layout={makeLayout({ signals: undefined })} />);

    expect(screen.queryByRole("heading", { name: "Signals" })).not.toBeInTheDocument();
  });
});

describe("DetailPage Schematic section (issue #1121)", () => {
  it("renders the diagram and provenance line when layout.schematic is present", () => {
    render(
      <DetailPage
        layout={makeLayout({
          schematic: {
            path: "schematic.svg",
            provenance: "Drawn from sky130_fd_sc_hd__inv_1.spice @ 9f8e7d6",
          },
        })}
      />,
    );

    expect(screen.getByRole("heading", { name: "Schematic" })).toBeInTheDocument();
    const img = screen.getByAltText("Schematic diagram of buf_4");
    expect(img).toHaveAttribute("src", "/blocks/sky130_fd_sc_hd__buf_4/schematic.svg");
    expect(
      screen.getByText("Drawn from sky130_fd_sc_hd__inv_1.spice @ 9f8e7d6"),
    ).toBeInTheDocument();
  });

  it("omits the Schematic section entirely when layout.schematic is absent", () => {
    render(<DetailPage layout={makeLayout({ schematic: undefined })} />);

    expect(screen.queryByRole("heading", { name: "Schematic" })).not.toBeInTheDocument();
  });
});

describe("DetailPage Specification inline markdown rendering", () => {
  it("parses inline backticks and relative repo markdown links (including ingested links missing trailing paren)", () => {
    const { container } = render(
      <DetailPage
        layout={makeLayout({
          slug: "asap7-riscv-core",
          name: "Asap7 Riscv Core",
          source: {
            repo: "2AMLogic/asap7-riscv-core",
            ref: "09ca37af7c44d1a6ee3fd410d005fb2ef4fac3bd",
            path: "layout/cve2_top.gds",
          },
          spec_summary: {
            status_note: "ratified in [`spec/core.md`](spec/core.md",
            rows: [
              {
                parameter: "DRC",
                target: "clean against the ratified ASAP7 rule deck under `klt`",
                stretch: "see [spec/soc.md](spec/soc.md",
                corner_binding: "see [DRM](https://example.com/drm) — all corners",
              },
            ],
          },
        })}
      />,
    );

    const specLink = screen.getByRole("link", { name: "spec/core.md" });
    expect(specLink).toHaveAttribute(
      "href",
      "https://github.com/2AMLogic/asap7-riscv-core/blob/09ca37af7c44d1a6ee3fd410d005fb2ef4fac3bd/spec/core.md",
    );
    const extLink = screen.getByRole("link", { name: "DRM" });
    expect(extLink).toHaveAttribute("href", "https://example.com/drm");
    expect(container.querySelectorAll("code").length).toBeGreaterThanOrEqual(2);
    expect(container.textContent).not.toContain("`");
    expect(container.textContent).not.toContain("](");
    expect(container.textContent).not.toContain("\u2014");
  });
});

describe("DetailPage Renders section (issue #942)", () => {
  it("shows the overview as a hero image, groups the rest below it with human-readable captions", () => {
    render(
      <DetailPage
        layout={makeLayout({
          renders: {
            overview: "renders/overview.png",
            "poly.drawing": "renders/66_20.png",
            layer_69_44: "renders/69_44.png",
            center_crop: "renders/center_crop/overview.png",
          },
        })}
      />,
    );

    expect(screen.getByText("Overview")).toBeInTheDocument();
    expect(screen.getByText("poly.drawing")).toBeInTheDocument();
    // A numeric-fallback id is reformatted as "Layer N/M" -- never shown
    // as the bare `69_44`-style id.
    expect(screen.getByText("Layer 69/44")).toBeInTheDocument();
    expect(screen.queryByText("69_44", { exact: true })).not.toBeInTheDocument();
    expect(screen.getByText("Zoomed crop")).toBeInTheDocument();

    const overviewImg = screen.getByAltText("Overview render of buf_4");
    expect(overviewImg).toHaveAttribute(
      "src",
      "/blocks/sky130_fd_sc_hd__buf_4/renders/overview.png",
    );
  });

  it("shows the placeholder text when no renders are present", () => {
    render(<DetailPage layout={makeLayout({ renders: undefined })} />);

    expect(screen.getByText("No renders yet.")).toBeInTheDocument();
  });
});

describe("DetailPage shared chrome & 3D FieldViewer", () => {
  it("wraps detail routes in shared Header and Footer via App", () => {
    render(
      <App
        data={{
          page: "detail",
          layout: makeLayout(),
          footer: {
            repoUrl: "https://github.com/2AMLogic/klayout-tools",
            buildSha: "abc1234",
            buildUrl: "https://github.com/2AMLogic/klayout-tools/commit/abc1234",
            year: 2026,
          },
        }}
      />,
    );

    expect(screen.getByRole("navigation", { name: "Sections" })).toBeInTheDocument();
    expect(screen.getByText("abc1234")).toBeInTheDocument();
  });

  it("mounts the 3D Electrostatic Field section when em_export_file is present", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        schema_version: 1,
        mesh: {
          vertices: [
            [0, 0, 0],
            [1, 0, 0],
            [0, 1, 0],
          ],
          cells: [[0, 1, 2]],
        },
        frames: [{ label: "D2 1V", scalar: [0, 0.5, 1] }],
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <DetailPage
        layout={makeLayout({
          slug: "sky130-bandgap",
          name: "Sky130 Bandgap",
          em_export_file: "sky130-bandgap.em-export.json",
        })}
      />,
    );

    expect(
      screen.getByRole("region", { name: "3D Electrostatic Field" }),
    ).toBeInTheDocument();
    expect(await screen.findByTestId("field-viewer")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/blocks/sky130-bandgap/sky130-bandgap.em-export.json",
      expect.anything(),
    );

    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
});
