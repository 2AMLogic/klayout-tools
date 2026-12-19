// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { TapeoutXrayBench } from "./TapeoutXrayBench";
import { GdsDropInspector } from "./GdsDropInspector";
import { buildTwoLevelFixture } from "@/lib/gds/gdsFixture";

beforeEach(() => {
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("TapeoutXrayBench", () => {
  it("renders all 8 pipeline stage tabs and switches CLI invocations + JSON receipts", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    render(<TapeoutXrayBench layouts={[]} />);

    const tablist = screen.getByRole("tablist", { name: /12-stage agent tapeout pipeline/i });
    const tabs = within(tablist).getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual([
      "01SPEC",
      "02gm/Id SIZE",
      "03SCHEMATIC",
      "04GDS LAYOUT",
      "05DRC / LVS",
      "063D PEX + MoM FIELD",
      "07PVT SPICE",
      "08SIGNOFF",
    ]);

    fireEvent.click(within(tablist).getByRole("tab", { name: /SPEC/ }));
    expect(screen.getByText(/klt kb show five-transistor-ota/)).toBeInTheDocument();

    fireEvent.click(within(tablist).getByRole("tab", { name: /DRC \/ LVS/ }));
    expect(screen.getByText(/klt drc 06-layout\.gds --deck sky130/)).toBeInTheDocument();
    expect(screen.getByText(/0 violations/)).toBeInTheDocument();

    fireEvent.click(within(tablist).getByRole("tab", { name: /SIGNOFF/ }));
    expect(screen.getByText(/ALL GATES MET/)).toBeInTheDocument();
  });

  it("mounts the 3D field export viewer on the 3D PEX + MoM FIELD tab", async () => {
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
        frames: [{ label: "D2 driven 1V", scalar: [0, 0.5, 1.0] }],
        capacitance: {
          conductors: ["D2", "D1"],
          matrix_farad: [
            [1.25e-14, -2.1e-15],
            [-2.1e-15, 1.24e-14],
          ],
        },
        provenance: {
          geometry: { source_layer: "met1 (68/20)", driven_conductor: "D2" },
          solve_parameters: { n_nodes: 30653, n_tets: 151200, length_um: 182.5 },
        },
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<TapeoutXrayBench layouts={[]} />);
    fireEvent.click(screen.getByRole("tab", { name: /3D PEX \+ MoM FIELD/ }));

    expect(await screen.findByTestId("field-viewer")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/blocks/sky130-bandgap/sky130-bandgap.em-export.json",
      expect.anything(),
    );

    fireEvent.click(screen.getByRole("button", { name: "gf180-bandgap" }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/blocks/gf180-bandgap/gf180-bandgap.em-export.json",
      expect.anything(),
    );
  });

  it("launches the in-browser WASM ngspice StimulusPlayground in 1 click from PVT SPICE", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    render(<TapeoutXrayBench layouts={[]} />);

    fireEvent.click(screen.getByRole("tab", { name: /PVT SPICE/ }));
    fireEvent.click(screen.getByRole("button", { name: /Launch Live WASM ngspice-45\.2/ }));

    expect(screen.getByTestId("stimulus-playground")).toBeInTheDocument();
  });
});

describe("GdsDropInspector", () => {
  it("parses a local .gds file client-side with zero network fetch and 5-PDK palette switcher", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    render(<GdsDropInspector />);

    const bytes = buildTwoLevelFixture();
    const file = new File([bytes], "sky130-demo.gds", { type: "application/octet-stream" });
    const input = screen.getByTestId("gds-file-input");
    fireEvent.change(input, { target: { files: [file] } });

    const dialog = await screen.findByRole("dialog", {
      name: "Interactive GDS viewer for sky130-demo.gds",
    });
    expect(dialog).toBeInTheDocument();
    expect(await within(dialog).findByTestId("gds-canvas-summary")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("PDK layer palette")).toBeInTheDocument();
    // Zero network requests: parsed 100% locally in memory.
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
