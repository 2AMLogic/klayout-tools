// @vitest-environment jsdom
/**
 * Interaction tests for the waveform viewer against a fixture `signals`
 * payload — covers zoom, cursor placement/readout, per-node visibility
 * toggles, and PVT corner overlay/selection (issue #100's test plan).
 *
 * Uses `@testing-library/react` (added by this issue; the rest of the site
 * suite is pure-logic vitest tests with no DOM dependency, so this file
 * opts into the `jsdom` environment per-file rather than switching the
 * whole suite's default).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { WaveformViewer } from "./WaveformViewer";
import type { LayoutSignals } from "@/data/types";
import type { WaveformData } from "./types";

const ttWaveform: WaveformData = {
  plotname: "Transient Analysis",
  variables: [
    { index: 0, name: "time", type: "time" },
    { index: 1, name: "v(in)", type: "voltage" },
    { index: 2, name: "v(out)", type: "voltage" },
  ],
  points: [
    [0, 0, 1.8],
    [1e-9, 0, 1.8],
    [1.5e-9, 1.8, 0],
    [2e-9, 1.8, 0],
  ],
};

const ssWaveform: WaveformData = {
  ...ttWaveform,
  points: [
    [0, 0, 1.62],
    [1e-9, 0, 1.62],
    [1.8e-9, 1.62, 0],
    [2e-9, 1.62, 0],
  ],
};

// Shaped like a real `blocks/<slug>/output/layout.json` `signals` section —
// i.e. `klt sim`'s own response fields (issue #99's pipeline) plus the
// viewer-facing `default_corner_id` / per-corner `waveform` path.
const signals: LayoutSignals = {
  schema_version: 1,
  engine: "ngspice",
  engine_version: "46",
  status: "pass",
  corner_count: 2,
  default_corner_id: "tt/1.800V/27C",
  passed: 2,
  failed: 0,
  errored: 0,
  measurements: [
    {
      name: "tphl",
      unit: "s",
      limits: null,
      status: "pass",
      worst_case: { corner_id: "ss/1.620V/125C", value: 1.9e-10, margin: null },
    },
  ],
  corners: [
    {
      corner_id: "tt/1.800V/27C",
      process: "tt",
      supply_v: { vdd: 1.8 },
      temperature_c: 27,
      status: "pass",
      runtime_s: 2.6,
      measurements: [{ name: "tphl", value: 8.2e-11, unit: "s", status: "pass", margin: 1e-10 }],
      diagnostics: [],
      waveform: "signals/tt_1.800V_27C.json",
    },
    {
      corner_id: "ss/1.620V/125C",
      process: "ss",
      supply_v: { vdd: 1.62 },
      temperature_c: 125,
      status: "pass",
      runtime_s: 2.7,
      measurements: [{ name: "tphl", value: 1.9e-10, unit: "s", status: "pass", margin: 1e-11 }],
      diagnostics: [],
      waveform: "signals/ss_1.620V_125C.json",
    },
  ],
};

function mockFetch() {
  return vi.fn((input: string | URL | Request) => {
    const url = String(input);
    const body = url.includes("ss_1.620V_125C") ? ssWaveform : ttWaveform;
    return Promise.resolve({
      ok: true,
      json: () => Promise.resolve(body),
    } as Response);
  });
}

beforeEach(() => {
  vi.stubGlobal("fetch", mockFetch());
  // jsdom returns a zero-size rect by default; the click handler bails out
  // when width is 0, so give the plot a stable, non-zero geometry.
  vi.spyOn(SVGElement.prototype, "getBoundingClientRect").mockReturnValue({
    x: 0,
    y: 0,
    width: 640,
    height: 260,
    top: 0,
    left: 0,
    right: 640,
    bottom: 260,
    toJSON: () => ({}),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("WaveformViewer", () => {
  it("loads the default corner's waveform and renders a plot", async () => {
    render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);

    expect(screen.getByLabelText("Toggle corner tt/1.800V/27C")).toBeChecked();
    expect(screen.getByLabelText("Toggle corner ss/1.620V/125C")).not.toBeChecked();

    await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());
    expect(screen.getByTestId("waveform-plot").querySelectorAll("path").length).toBeGreaterThan(0);
  });

  it("supports PVT corner overlay/selection", async () => {
    render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);
    await waitFor(() =>
      expect(screen.getByTestId("waveform-plot").querySelectorAll("path").length).toBeGreaterThan(0),
    );
    const initialPaths = screen.getByTestId("waveform-plot").querySelectorAll("path").length;

    fireEvent.click(screen.getByLabelText("Toggle corner ss/1.620V/125C"));

    await waitFor(() => {
      const paths = screen.getByTestId("waveform-plot").querySelectorAll("path").length;
      expect(paths).toBeGreaterThan(initialPaths);
    });
    expect(screen.getByLabelText("Toggle corner ss/1.620V/125C")).toBeChecked();
  });

  it("supports per-node visibility toggles", async () => {
    render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);
    await waitFor(() => expect(screen.getByLabelText("Toggle signal v(out)")).toBeInTheDocument());

    const beforeCount = screen.getByTestId("waveform-plot").querySelectorAll("path").length;
    fireEvent.click(screen.getByLabelText("Toggle signal v(out)"));

    await waitFor(() => {
      const afterCount = screen.getByTestId("waveform-plot").querySelectorAll("path").length;
      expect(afterCount).toBeLessThan(beforeCount);
    });
    expect(screen.getByLabelText("Toggle signal v(out)")).not.toBeChecked();
  });

  it("keeps a node toggle made before the default selection effect flushes (issue #11461)", async () => {
    render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);
    // The click is issued from a MutationObserver callback so it lands in the
    // microtask right after the commit that renders the checkboxes — before
    // React flushes the passive effect that selects every node by default.
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", false);
    await new Promise<void>((resolve) => {
      const observer = new MutationObserver(() => {
        const box = screen.queryByLabelText("Toggle signal v(out)");
        if (!box) return;
        observer.disconnect();
        box.click();
        resolve();
      });
      observer.observe(document.body, { childList: true, subtree: true });
    });
    await new Promise((r) => setTimeout(r, 50));

    expect(screen.getByLabelText("Toggle signal v(out)")).not.toBeChecked();
  });

  it("places a cursor on click and shows a readout", async () => {
    render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);
    await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());

    expect(screen.queryByTestId("cursor-readout")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("waveform-plot"), { clientX: 320, clientY: 100 });

    await waitFor(() => expect(screen.getByTestId("cursor-readout")).toBeInTheDocument());
    const readout = within(screen.getByTestId("cursor-readout"));
    expect(readout.getByText(/tt\/1\.800V\/27C · v\(out\)/)).toBeInTheDocument();
  });

  it("supports zoom in/out/reset", async () => {
    render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);
    await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());

    const domainLabel = () => screen.getByText(/–/).textContent ?? "";
    const fullRangeText = domainLabel();

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await waitFor(() => expect(domainLabel()).not.toBe(fullRangeText));

    fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
    await waitFor(() => expect(domainLabel()).toBe(fullRangeText));
  });

  it("overlays a liveWaveform as an extra, auto-selected corner (issue #151 playground)", async () => {
    const liveData: WaveformData = {
      plotname: "Transient Analysis",
      variables: [
        { index: 0, name: "time", type: "time" },
        { index: 1, name: "v(y)", type: "voltage" },
      ],
      points: [
        [0, 1.8],
        [1e-9, 0],
      ],
    };

    const { rerender } = render(
      <WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} liveWaveform={null} />,
    );
    await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());
    const beforeCount = screen.getByTestId("waveform-plot").querySelectorAll("path").length;
    expect(screen.queryByLabelText("Toggle corner live (tt)")).not.toBeInTheDocument();

    rerender(
      <WaveformViewer
        slug="sky130_fd_sc_hd__inv_1"
        signals={signals}
        liveWaveform={{ id: "live:tt", label: "live (tt)", data: liveData }}
      />,
    );

    await waitFor(() => expect(screen.getByLabelText("Toggle corner live (tt)")).toBeChecked());
    await waitFor(() => {
      const afterCount = screen.getByTestId("waveform-plot").querySelectorAll("path").length;
      expect(afterCount).toBeGreaterThan(beforeCount);
    });
  });

  it("renders a 'no signals data' message for an empty corners list", () => {
    render(
      <WaveformViewer
        slug="sky130_fd_sc_hd__inv_1"
        signals={{ ...signals, corner_count: 0, passed: 0, corners: [] }}
      />,
    );
    expect(screen.getByText("No signals data.")).toBeInTheDocument();
  });

  describe("zero real corners + liveWaveform only (issue #850's S-parameter plot)", () => {
    // Shaped like the EM gallery's S11 plot: no real PVT corners at all, only
    // a synthesized liveWaveform overlay.
    const emptySignals: LayoutSignals = {
      schema_version: 1,
      engine: "geode-fem",
      engine_version: null,
      status: "pass",
      corner_count: 0,
      passed: 0,
      failed: 0,
      errored: 0,
      measurements: [],
      corners: [],
    };
    const s11Data: WaveformData = {
      plotname: "S11 (patch_antenna)",
      variables: [
        { index: 0, name: "frequency_hz", type: "frequency" },
        { index: 1, name: "s11_db", type: "gain" },
      ],
      points: [
        [2e9, -0.39],
        [2.1e9, -0.7],
        [2.2e9, -2.71],
      ],
    };

    it("renders the plot instead of 'No signals data' when corners is empty but liveWaveform is supplied", async () => {
      render(
        <WaveformViewer
          slug="patch_antenna"
          signals={emptySignals}
          liveWaveform={{ id: "s11", label: "S11 (patch_antenna)", data: s11Data }}
        />,
      );
      expect(screen.queryByText("No signals data.")).not.toBeInTheDocument();
      await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());
      expect(screen.getByTestId("waveform-plot").querySelectorAll("path").length).toBeGreaterThan(0);
    });

    it("still renders 'No signals data' when corners is empty and there is no liveWaveform", () => {
      render(<WaveformViewer slug="patch_antenna" signals={emptySignals} />);
      expect(screen.getByText("No signals data.")).toBeInTheDocument();
    });
  });

  describe("controlled cursorX (issue #850's frequency slider)", () => {
    const s11Data: WaveformData = {
      plotname: "S11 (patch_antenna)",
      variables: [
        { index: 0, name: "frequency_hz", type: "frequency" },
        { index: 1, name: "s11_db", type: "gain" },
      ],
      points: [
        [2e9, -0.39],
        [2.1e9, -0.7],
        [2.2e9, -2.71],
      ],
    };
    const emptySignals: LayoutSignals = {
      schema_version: 1,
      engine: "geode-fem",
      engine_version: null,
      status: "pass",
      corner_count: 0,
      passed: 0,
      failed: 0,
      errored: 0,
      measurements: [],
      corners: [],
    };

    it("places the cursor at an externally-supplied cursorX without a click", async () => {
      render(
        <WaveformViewer
          slug="patch_antenna"
          signals={emptySignals}
          liveWaveform={{ id: "s11", label: "S11", data: s11Data }}
          cursorX={2.1e9}
        />,
      );
      await waitFor(() => expect(screen.getByTestId("cursor-readout")).toBeInTheDocument());
    });

    it("moves the cursor when the controlled cursorX prop changes, via rerender", async () => {
      const { rerender } = render(
        <WaveformViewer
          slug="patch_antenna"
          signals={emptySignals}
          liveWaveform={{ id: "s11", label: "S11", data: s11Data }}
          cursorX={2e9}
        />,
      );
      await waitFor(() => expect(screen.getByTestId("cursor-readout")).toBeInTheDocument());
      const before = screen.getByTestId("cursor-readout").textContent;

      rerender(
        <WaveformViewer
          slug="patch_antenna"
          signals={emptySignals}
          liveWaveform={{ id: "s11", label: "S11", data: s11Data }}
          cursorX={2.2e9}
        />,
      );
      await waitFor(() => expect(screen.getByTestId("cursor-readout").textContent).not.toBe(before));
    });

    it("fires onCursorXChange on a plot click without moving the externally-controlled cursor", async () => {
      const onCursorXChange = vi.fn();
      render(
        <WaveformViewer
          slug="patch_antenna"
          signals={emptySignals}
          liveWaveform={{ id: "s11", label: "S11", data: s11Data }}
          cursorX={2e9}
          onCursorXChange={onCursorXChange}
        />,
      );
      await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());

      fireEvent.click(screen.getByTestId("waveform-plot"), { clientX: 320, clientY: 100 });

      await waitFor(() => expect(onCursorXChange).toHaveBeenCalled());
      // Controlled: the readout still reflects the `cursorX` prop (2e9 ->
      // "2.00 G", per `formatEngineering`), not the click, until the parent
      // re-renders with a new `cursorX`.
      expect(screen.getByTestId("cursor-readout")).toHaveTextContent("2.00 G");
    });

    it("uncontrolled cursor (cursorX omitted) still places via click, unchanged pre-#850 behavior", async () => {
      render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={signals} />);
      await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());
      expect(screen.queryByTestId("cursor-readout")).not.toBeInTheDocument();

      fireEvent.click(screen.getByTestId("waveform-plot"), { clientX: 320, clientY: 100 });

      await waitFor(() => expect(screen.getByTestId("cursor-readout")).toBeInTheDocument());
    });
  });

  describe("no-traces (measurements-only) shape (issue #653)", () => {
    // Shaped like the canary blocks' `signals`: real per-corner measurement
    // data, but no corner carries a `waveform` artifact (no `signals/`
    // directory staged for these blocks at all).
    const noTraceSignals: LayoutSignals = {
      ...signals,
      corners: signals.corners.map(({ waveform: _waveform, ...corner }) => corner),
    };

    it("renders a static measurements table instead of the corner-toggle + plot UI", async () => {
      render(<WaveformViewer slug="sky130-bandgap" signals={noTraceSignals} />);

      // The interactive affordances a plot that can never draw must not
      // appear at all.
      expect(screen.queryByLabelText(/Toggle corner/)).not.toBeInTheDocument();
      expect(screen.queryByRole("group", { name: "PVT corner selection" })).not.toBeInTheDocument();
      expect(screen.queryByTestId("waveform-plot")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Zoom in" })).not.toBeInTheDocument();

      // The per-corner measurement evidence is surfaced as a static table.
      const table = screen.getByTestId("signals-measurements-table");
      expect(table).toBeInTheDocument();
      expect(within(table).getByText("tt/1.800V/27C")).toBeInTheDocument();
      expect(within(table).getByText("ss/1.620V/125C")).toBeInTheDocument();
      expect(within(table).getAllByText("tphl").length).toBe(2);
      // No fetch should ever be attempted -- there is no waveform to load.
      expect(global.fetch).not.toHaveBeenCalled();
    });

    it("renders a row for a corner with zero measurements", () => {
      const emptyMeasurementSignals: LayoutSignals = {
        ...noTraceSignals,
        corners: [{ ...noTraceSignals.corners[0], measurements: [] }],
      };
      render(<WaveformViewer slug="gf180-bandgap" signals={emptyMeasurementSignals} />);

      const table = screen.getByTestId("signals-measurements-table");
      expect(within(table).getByText("tt/1.800V/27C")).toBeInTheDocument();
      expect(within(table).getByText("No measurements.")).toBeInTheDocument();
    });

    it("still renders the interactive plot when only SOME corners have a waveform", async () => {
      const mixedSignals: LayoutSignals = {
        ...signals,
        corners: [signals.corners[0], { ...signals.corners[1], waveform: undefined }],
      };
      render(<WaveformViewer slug="sky130_fd_sc_hd__inv_1" signals={mixedSignals} />);

      expect(screen.getByLabelText("Toggle corner tt/1.800V/27C")).toBeInTheDocument();
      expect(screen.queryByTestId("signals-measurements-table")).not.toBeInTheDocument();
      await waitFor(() => expect(screen.getByTestId("waveform-plot")).toBeInTheDocument());
    });
  });
});
