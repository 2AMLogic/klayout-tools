import { Suspense, lazy, useEffect, useState } from "react";
import type { Layout, LayoutSignals } from "@/data/types";
import { BlockFieldPanel } from "@/components/field";
import { StimulusPlayground } from "@/components/playground";
import { GdsViewer } from "@/components/layout";

const GdsCanvas = lazy(() => import("@/components/layout/GdsCanvas"));

const REPO_PIPELINE =
  "https://github.com/2AMLogic/klayout-tools/tree/main/examples/design-pipeline";

export type XrayStageId =
  | "spec"
  | "size"
  | "schematic"
  | "layout"
  | "drc-lvs"
  | "pex-field"
  | "pvt-spice"
  | "signoff";

interface StageMeta {
  id: XrayStageId;
  code: string;
  label: string;
  stages: string;
  title: string;
  artifactFile: string;
  cliCommand: string;
  jsonReceipt: string;
}

const STAGES: readonly StageMeta[] = [
  {
    id: "spec",
    code: "01",
    label: "SPEC",
    stages: "S1–S4",
    title: "Proposal → Budget Partition → Block Spec → KB Topology",
    artifactFile: "03-blockspec.json",
    cliCommand: `# Query the circuit-design knowledge base for a sky130 1.8 V reference buffer
klt kb search "unity-gain buffer" --format json
klt kb show five-transistor-ota --format json`,
    jsonReceipt: `{
  "schema": "klt.pipeline.blockspec/1",
  "stage": "S3",
  "block": "ota_buffer",
  "topology_ref": "kb:five-transistor-ota",
  "process_environment": {
    "pdk": "sky130A",
    "supply_v": { "nominal": 1.8, "range": [1.62, 1.98] },
    "temperature_c": { "range": [-40, 125] },
    "process_corners": ["tt", "ss", "ff", "sf", "fs"],
    "load_cap_pf": 1.0
  },
  "electrical": {
    "dc_open_loop_gain_db": { "min": 30 },
    "unity_gain_bandwidth_hz": { "min": 5000000 },
    "phase_margin_deg": { "min": 60 },
    "supply_current_ua": { "max": 60 }
  }
}`,
  },
  {
    id: "size",
    code: "02",
    label: "gm/Id SIZE",
    stages: "S5",
    title: "Coupled Diff-Pair + Current-Mirror + Tail Transistor Sizing",
    artifactFile: "05-sizing.json",
    cliCommand: `# Coupled gm/Id transistor sizing scored directly against ngspice
klt size examples/design-pipeline/size.request.json --format json`,
    jsonReceipt: `{
  "schema": "klt.pipeline.sizing/1",
  "stage": "S5",
  "topology_ref": "kb:five-transistor-ota",
  "bias": { "ibias_ua": 20, "tail_current_ua": 20, "mirror_ratio": "1:1 (M5b:M5)" },
  "devices": {
    "M1": { "role": "input pair (-)", "model": "sky130_fd_pr__nfet_01v8", "w_um": 8, "l_um": 0.5 },
    "M2": { "role": "input pair (+)", "model": "sky130_fd_pr__nfet_01v8", "w_um": 8, "l_um": 0.5 },
    "M3": { "role": "PMOS mirror diode", "model": "sky130_fd_pr__pfet_01v8", "w_um": 6, "l_um": 1.0 },
    "M4": { "role": "PMOS mirror output", "model": "sky130_fd_pr__pfet_01v8", "w_um": 6, "l_um": 1.0 },
    "M5": { "role": "NMOS tail", "model": "sky130_fd_pr__nfet_01v8", "w_um": 10, "l_um": 1.0 }
  }
}`,
  },
  {
    id: "schematic",
    code: "03",
    label: "SCHEMATIC",
    stages: "S6",
    title: "Headless Schematic Export & Drift-Gated SPICE Netlist",
    artifactFile: "ota_5t.spice",
    cliCommand: `# Headless xschem -> SPICE netlist extraction (no X11/GUI, drift-checked)
klt netlist design/ota_5t.sch -o ota_5t.spice --check --format json`,
    jsonReceipt: `* examples/design-pipeline/ota_5t.spice (sky130A 5T OTA core)
.subckt ota_5t inp inn out vdd vss ibias
XM1 n1  inn tail vss sky130_fd_pr__nfet_01v8 W=8   L=0.5 nf=1 m=1
XM2 out inp tail vss sky130_fd_pr__nfet_01v8 W=8   L=0.5 nf=1 m=1
XM3 n1  n1  vdd  vdd sky130_fd_pr__pfet_01v8 W=6   L=1.0 nf=1 m=1
XM4 out n1  vdd  vdd sky130_fd_pr__pfet_01v8 W=6   L=1.0 nf=1 m=1
XM5 tail ibias vss vss sky130_fd_pr__nfet_01v8 W=10 L=1.0 nf=1 m=1
XM5b ibias ibias vss vss sky130_fd_pr__nfet_01v8 W=10 L=1.0 nf=1 m=1
.ends ota_5t`,
  },
  {
    id: "layout",
    code: "04",
    label: "GDS LAYOUT",
    stages: "S7",
    title: "Parametric PCell Generation & Channel-Routed GDSII Composition",
    artifactFile: "06-layout.json",
    cliCommand: `# Generate unit PCells from S5 sizing, then place & route into 06-layout.gds
klt gen mos_array --params '{"w_um":10,"l_um":1,"rows":1,"cols":1}' --pdk sky130A -o 06-gen-tail.gds --format json
klt gen diff_pair --params '{"w_um":8,"l_um":0.5,"mirror":false}' --pdk sky130A -o 06-gen-diffpair.gds --format json
klt gen diff_pair --params '{"w_um":6,"l_um":1,"mirror":true}' --pdk sky130A -o 06-gen-mirror.gds --format json
klt gen-compose 06-layout.request.json --format json`,
    jsonReceipt: `{
  "schema_version": 1,
  "generator": "gen-compose",
  "cell_name": "ota_5t_layout_0",
  "gds_path": "06-layout.gds",
  "pdk": { "name": "sky130A", "variant": "sky130A" },
  "dbu_um": 0.001,
  "bbox_um": { "x0": 0.0, "y0": -0.15, "x1": 7.02, "y1": 17.39 },
  "nets": [
    { "net": "TAIL_A", "routed": true, "route_length_um": 2.42, "status": "routed" },
    { "net": "TAIL_B", "routed": true, "route_length_um": 9.39, "status": "routed" },
    { "net": "N1",     "routed": true, "status": "routed" },
    { "net": "VOUT",   "routed": true, "status": "routed" }
  ],
  "unrouted_nets": []
}`,
  },
  {
    id: "drc-lvs",
    code: "05",
    label: "DRC / LVS",
    stages: "S8–S9",
    title: "Headless Sky130 DRC, Geometry Extraction & LVS Netlist Match",
    artifactFile: "06-drc.result.json",
    cliCommand: `# Run DRC, extract device+geometry SPICE, and prove LVS equivalence
klt drc 06-layout.gds --deck sky130 --format json
klt extract 06-layout.gds --deck sky130 --top ota_5t_layout_0 -o 07-extract.spice --format json
klt lvs 08-lvs.request.json --format json`,
    jsonReceipt: `{
  "drc": {
    "schema_version": 2,
    "file": "06-layout.gds",
    "deck": "sky130",
    "status": "clean",
    "violation_count": 0,
    "layers_checked": ["65/20", "66/20", "66/44", "67/20"]
  },
  "lvs": {
    "schema_version": 1,
    "status": "match",
    "error_count": 0,
    "counts": {
      "devices": { "layout": 5, "reference": 5, "matched": 5 },
      "nets":    { "layout": 12, "reference": 12, "matched": 12 },
      "pins":    { "layout": 4, "reference": 4, "matched": 4 }
    }
  }
}`,
  },
  {
    id: "pex-field",
    code: "06",
    label: "3D PEX + MoM FIELD",
    stages: "S10–S11",
    title: "Parasitic R/L/C Extraction (Rust MoM) & 3D Electrostatic Field Solve",
    artifactFile: "11-pex-mom.result.json",
    cliCommand: `# Extract layout parasitics + solve 3D conductor R/L/C via Rust Method-of-Moments
klt pex 06-layout.gds 10-pex.request.json --deck sky130 -o 10-pex-extracted.spice --format json
klt mom 11-mom-tail-segment.gds 11-mom-tail-segment.spec.json --format json`,
    jsonReceipt: `{
  "schema_version": 2,
  "file": "11-mom-tail-segment.gds",
  "conductors": ["tail_li1_segment"],
  "panel_count": 1008,
  "filament_count": 4,
  "background_permittivity": 3.9,
  "capacitance_matrix_ff": [[0.562988]],
  "inductance_matrix_nh":  [[0.008321]],
  "resistance_ohm":        [304.7619],
  "pex_delta_rows_passed": "18 / 18"
}`,
  },
  {
    id: "pvt-spice",
    code: "07",
    label: "PVT SPICE",
    stages: "S10 & S12",
    title: "20-Corner PVT Sweep + Live In-Browser WASM ngspice-45.2",
    artifactFile: "sim-ac.result.json",
    cliCommand: `# Run 5-process x 2-supply x 2-temp corner matrix & post-extraction verification
klt sim sim-ac.request.json --format json
klt sim 09-sim.request.json --format json
klt pex 06-layout.gds --deck sky130 --measure-command 'uv run python3 12-pex-external.probe.py' --format json`,
    jsonReceipt: `{
  "schema_version": 3,
  "status": "pass",
  "corner_count": 20,
  "passed": 20,
  "failed": 0,
  "environment": { "engine": "ngspice", "pdk": "sky130A" },
  "measurements": [
    { "name": "gain_db", "status": "pass", "worst_case": { "corner_id": "sf/1.620V/125C", "value": 37.50, "margin": 7.50 } },
    { "name": "ugf",     "status": "pass", "worst_case": { "corner_id": "ss/1.620V/125C", "value": 21830000, "margin": 16830000 } },
    { "name": "pm_deg",  "status": "pass", "worst_case": { "corner_id": "ss/1.980V/-40C", "value": 85.74, "margin": 25.74 } },
    { "name": "isup_ua", "status": "pass", "worst_case": { "corner_id": "sf/1.980V/125C", "value": 39.22, "margin": 20.78 } }
  ]
}`,
  },
  {
    id: "signoff",
    code: "08",
    label: "SIGNOFF",
    stages: "S1–S12",
    title: "Hash-Pinned Envelope Aggregation & Host-Path-Free Provenance",
    artifactFile: "12-pex-external.result.json",
    cliCommand: `# Aggregate DRC, LVS, extraction, and PVT simulation envelopes into one verdict
klt signoff 06-drc.result.json 08-lvs.result.json 09-sim.result.json 10-pex.result.json --format json
klt env-provenance lint-envelope examples/design-pipeline/*.json`,
    jsonReceipt: `{
  "verdict": "PASS",
  "block": "sky130-ota-5t (ota_5t_layout_0)",
  "pdk": "sky130A (open_pdks c6d73a35f524)",
  "gates": {
    "drc":            { "status": "clean", "violations": 0 },
    "lvs":            { "status": "match", "devices": "5/5", "nets": "12/12", "pins": "4/4" },
    "sim_schematic":  { "status": "pass",  "corners": "20/20" },
    "sim_extracted":  { "status": "pass",  "corners": "6/6" },
    "pex_delta":      { "status": "pass",  "rows": "18/18" },
    "env_provenance": { "status": "clean", "leaked_host_paths": 0 }
  }
}`,
  },
];

/** Minimal fallback signals record for `sky130_fd_sc_hd__inv_1` when `layouts` has not loaded it. */
const FALLBACK_INV_SIGNALS: LayoutSignals = {
  schema_version: 1,
  engine: "ngspice",
  engine_version: "45.2",
  status: "pass",
  corner_count: 3,
  default_corner_id: "tt/1.800V/27C",
  passed: 3,
  failed: 0,
  errored: 0,
  measurements: [
    {
      name: "tphl",
      unit: "s",
      limits: null,
      status: "pass",
      worst_case: { corner_id: "tt/1.800V/27C", value: 3.52e-11, margin: null },
    },
    {
      name: "tplh",
      unit: "s",
      limits: null,
      status: "pass",
      worst_case: { corner_id: "tt/1.800V/27C", value: 1.025e-10, margin: null },
    },
  ],
  corners: [
    {
      corner_id: "tt/1.800V/27C",
      process: "tt",
      supply_v: { vdd: 1.8 },
      temperature_c: 27,
      status: "pass",
      runtime_s: 0.4,
      waveform: "waveforms/tt_1.800V_27C.json",
      measurements: [
        { name: "tphl", value: 3.52e-11, unit: "s", status: "pass", margin: null },
        { name: "tplh", value: 1.025e-10, unit: "s", status: "pass", margin: null },
      ],
      diagnostics: [],
    },
  ],
};

export interface TapeoutXrayBenchProps {
  layouts: Layout[];
}

export function TapeoutXrayBench({ layouts }: TapeoutXrayBenchProps) {
  // Default to "schematic" on SSR/initial paint (zero network fetch on mount,
  // crisp SVG artifact immediately visible, instant switch to GDS/3D Field/WASM SPICE).
  const [activeId, setActiveId] = useState<XrayStageId>("schematic");
  const [isClient, setIsClient] = useState(false);
  const [isFullscreenGds, setIsFullscreenGds] = useState(false);
  const [fieldBlock, setFieldBlock] = useState<"sky130-bandgap" | "gf180-bandgap">(
    "sky130-bandgap",
  );
  const [showLiveWasmSpice, setShowLiveWasmSpice] = useState(false);

  useEffect(() => {
    setIsClient(true);
  }, []);

  const stage = STAGES.find((s) => s.id === activeId) ?? STAGES[0];
  const invLayout = layouts.find((l) => l.slug === "sky130_fd_sc_hd__inv_1");
  const playgroundSignals = invLayout?.signals ?? FALLBACK_INV_SIGNALS;

  return (
    <div
      data-testid="tapeout-xray-bench"
      className="mt-3 rounded-[3px] border border-border bg-panel p-3.5 sm:p-4"
    >
      {/* Hard-cut 8-stop stage selector bar */}
      <div
        role="tablist"
        aria-label="12-stage agent tapeout pipeline"
        className="flex flex-wrap items-center gap-1.5 border-b border-border pb-3.5"
      >
        {STAGES.map((item, idx) => {
          const selected = item.id === activeId;
          return (
            <div key={item.id} className="flex items-center gap-1.5">
              {idx > 0 && (
                <span aria-hidden="true" className="font-mono text-[0.7rem] text-fog-dim/60">
                  &rarr;
                </span>
              )}
              <button
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setActiveId(item.id)}
                className={`rounded border px-2.5 py-1 font-mono text-[0.74rem] tracking-wide focus-visible:outline-none ${
                  selected
                    ? "border-orange bg-orange/15 font-semibold text-orange"
                    : "border-border bg-night text-fog-dim hover:border-cyan hover:text-cyan focus-visible:border-cyan"
                }`}
              >
                <span className="mr-1 opacity-60">{item.code}</span>
                {item.label}
              </button>
            </div>
          );
        })}
      </div>

      {/* Stage header strip */}
      <div className="mt-3.5 flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <span className="rounded border border-cyan/50 bg-night px-2 py-0.5 font-mono text-[0.7rem] text-cyan">
            {stage.stages}
          </span>
          <h3 className="mt-1.5 font-mono text-[1rem] text-orange sm:inline sm:mt-0 sm:ml-2.5">
            {stage.title}
          </h3>
        </div>
        <a
          href={`${REPO_PIPELINE}/${stage.artifactFile}`}
          target="_blank"
          rel="noopener noreferrer"
          className="font-mono text-[0.75rem] text-cyan no-underline hover:underline"
        >
          examples/design-pipeline/{stage.artifactFile} ↗
        </a>
      </div>

      {/* Split instrument bench: Physical artifact (left) + klt JSON contract (right) */}
      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* LEFT PANE: Physical / visual silicon artifact */}
        <div className="flex flex-col justify-between rounded-[3px] border border-border bg-night p-3.5 lg:col-span-7">
          {stage.id === "spec" && (
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  TARGET SPECIFICATION · sky130A 5T OTA BUFFER
                </span>
                <span className="font-mono text-[0.72rem] text-fog-dim">
                  kb:five-transistor-ota
                </span>
              </div>
              <table className="w-full border-collapse font-mono text-[0.78rem]">
                <thead>
                  <tr className="border-b border-border text-left text-fog-dim">
                    <th className="py-1.5 pr-3">Parameter</th>
                    <th className="py-1.5 pr-3">Contract Limit</th>
                    <th className="py-1.5">PVT Scope</th>
                  </tr>
                </thead>
                <tbody className="text-fog">
                  <tr className="border-b border-border/50">
                    <td className="py-1.5 pr-3 text-cyan">Open-loop DC gain</td>
                    <td className="py-1.5 pr-3">&ge; 30 dB</td>
                    <td className="py-1.5 text-fog-dim">5 corners &times; 1.62–1.98 V</td>
                  </tr>
                  <tr className="border-b border-border/50">
                    <td className="py-1.5 pr-3 text-cyan">Unity-gain bandwidth</td>
                    <td className="py-1.5 pr-3">&ge; 5.0 MHz</td>
                    <td className="py-1.5 text-fog-dim">CL = 1.0 pF switched-cap</td>
                  </tr>
                  <tr className="border-b border-border/50">
                    <td className="py-1.5 pr-3 text-cyan">Phase margin</td>
                    <td className="py-1.5 pr-3">&ge; 60&deg;</td>
                    <td className="py-1.5 text-fog-dim">&minus;40 &deg;C to +125 &deg;C</td>
                  </tr>
                  <tr className="border-b border-border/50">
                    <td className="py-1.5 pr-3 text-cyan">Core supply current</td>
                    <td className="py-1.5 pr-3">&le; 60 &mu;A</td>
                    <td className="py-1.5 text-fog-dim">118.8 &mu;W ceiling @ 1.98 V</td>
                  </tr>
                  <tr>
                    <td className="py-1.5 pr-3 text-cyan">Output valid window</td>
                    <td className="py-1.5 pr-3">0.30 – 1.50 V</td>
                    <td className="py-1.5 text-fog-dim">Vcm = 0.90 V mid-rail</td>
                  </tr>
                </tbody>
              </table>
              <p className="font-mono text-[0.73rem] text-fog-dim">
                20-corner matrix (tt/ss/ff/sf/fs &times; 1.62/1.98 V &times; &minus;40/125 &deg;C) locked before
                sizing begins.
              </p>
            </div>
          )}

          {stage.id === "size" && (
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  COUPLED gm/Id SIZING MATRIX · LOOP-A CONVERGED
                </span>
                <span className="font-mono text-[0.72rem] text-orange">Ibias = 20 &mu;A</span>
              </div>
              <table className="w-full border-collapse font-mono text-[0.78rem]">
                <thead>
                  <tr className="border-b border-border text-left text-fog-dim">
                    <th className="py-1.5 pr-2">Device</th>
                    <th className="py-1.5 pr-2">Role</th>
                    <th className="py-1.5 pr-2">Sky130 Primitive</th>
                    <th className="py-1.5 text-right">W / L (&mu;m)</th>
                  </tr>
                </thead>
                <tbody className="text-fog">
                  <tr className="border-b border-border/50">
                    <td className="py-1.5 pr-2 text-orange">M1, M2</td>
                    <td className="py-1.5 pr-2">Diff input pair</td>
                    <td className="py-1.5 pr-2 text-fog-dim">nfet_01v8</td>
                    <td className="py-1.5 text-right text-cyan">8.0 / 0.5</td>
                  </tr>
                  <tr className="border-b border-border/50">
                    <td className="py-1.5 pr-2 text-orange">M3, M4</td>
                    <td className="py-1.5 pr-2">PMOS current mirror</td>
                    <td className="py-1.5 pr-2 text-fog-dim">pfet_01v8</td>
                    <td className="py-1.5 text-right text-cyan">6.0 / 1.0</td>
                  </tr>
                  <tr>
                    <td className="py-1.5 pr-2 text-orange">M5, M5b</td>
                    <td className="py-1.5 pr-2">Tail sink + replica</td>
                    <td className="py-1.5 pr-2 text-fog-dim">nfet_01v8</td>
                    <td className="py-1.5 text-right text-cyan">10.0 / 1.0</td>
                  </tr>
                </tbody>
              </table>
              <div className="rounded border border-border bg-panel p-2.5 font-mono text-[0.73rem] text-fog-dim">
                <span className="text-orange">Pass 1 &rarr; Pass 2 Loop-A trace:</span> Pass 1 flagged{" "}
                <code>19.3 dB @ sf/1.62V/-40C</code> from open-loop DC float; adding{" "}
                <code>Lfb/Cfb</code> unity-DC feedback closed 20/20 corners at{" "}
                <span className="text-cyan">37.50 dB</span> worst-case with zero W/L churn.
              </div>
            </div>
          )}

          {stage.id === "schematic" && (
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  SCHEMATIC TOPOLOGY · sky130-ota-5t (6 MOS + Iref)
                </span>
                <a
                  href="/sky130-ota-5t/"
                  className="font-mono text-[0.73rem] text-cyan no-underline hover:underline"
                >
                  Block page &rarr;
                </a>
              </div>
              <figure className="overflow-hidden rounded-[3px] border border-border bg-panel p-2">
                <img
                  src="/blocks/sky130-ota-5t/schematic.svg"
                  alt="Schematic diagram of the sky130 5-transistor OTA"
                  className="block max-h-[19rem] w-full object-contain"
                />
              </figure>
              <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[0.73rem] text-fog-dim">
                <span>1:1 device transcription of examples/design-pipeline/ota_5t.spice</span>
                <button
                  type="button"
                  onClick={() => setActiveId("layout")}
                  className="rounded border border-orange px-2.5 py-1 text-orange hover:border-cyan hover:text-cyan"
                >
                  Inspect generated GDS &rarr;
                </button>
              </div>
            </div>
          )}

          {stage.id === "layout" && (
            <div className="flex h-full min-h-[22rem] flex-col gap-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  LIVE GDSII STREAM · 06-layout.gds (7.02 &times; 17.54 &mu;m · sky130A)
                </span>
                <button
                  type="button"
                  onClick={() => setIsFullscreenGds(true)}
                  className="rounded border border-border bg-panel px-2.5 py-0.5 font-mono text-[0.73rem] text-fog hover:border-cyan hover:text-cyan"
                >
                  Fullscreen viewer
                </button>
              </div>
              <div className="flex min-h-[18rem] flex-1 flex-col">
                {isClient ? (
                  <Suspense
                    fallback={
                      <p className="m-auto font-mono text-[0.8rem] text-fog-dim">
                        Loading ota_5t_layout_0 GDS stream…
                      </p>
                    }
                  >
                    <GdsCanvas
                      fileUrl="/xray/06-layout.gds"
                      displayName="ota_5t_layout_0 (06-layout.gds)"
                      pdkFamily="sky130"
                      compact={true}
                    />
                  </Suspense>
                ) : (
                  <p className="m-auto font-mono text-[0.8rem] text-fog-dim">
                    Interactive client-side GDSII canvas (06-layout.gds)
                  </p>
                )}
              </div>
              <GdsViewer
                isOpen={isFullscreenGds}
                onClose={() => setIsFullscreenGds(false)}
                fileUrl="/xray/06-layout.gds"
                pdkFamily="sky130"
                displayName="ota_5t_layout_0 (examples/design-pipeline/06-layout.gds)"
                allowPdkSwitch={true}
              />
            </div>
          )}

          {stage.id === "drc-lvs" && (
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  PHYSICAL VERIFICATION &amp; EXTRACTED SPICE · 0 ERRORS
                </span>
                <span className="rounded border border-cyan/60 bg-cyan/10 px-2 py-0.5 font-mono text-[0.7rem] text-cyan">
                  DRC CLEAN · LVS MATCH
                </span>
              </div>
              <div className="grid grid-cols-3 gap-2 font-mono text-[0.76rem]">
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.66rem] text-fog-dim uppercase">Sky130 DRC</span>
                  <span className="text-[1rem] font-semibold text-cyan">0 violations</span>
                  <span className="block text-[0.7rem] text-fog-dim">17 active rules checked</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.66rem] text-fog-dim uppercase">KLayout LVS</span>
                  <span className="text-[1rem] font-semibold text-cyan">5 / 5 MOS</span>
                  <span className="block text-[0.7rem] text-fog-dim">12/12 nets · 4/4 pins</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.66rem] text-fog-dim uppercase">Extracted Geometry</span>
                  <span className="text-[1rem] font-semibold text-orange">AS/AD/PS/PD</span>
                  <span className="block text-[0.7rem] text-fog-dim">07-extract.spice</span>
                </div>
              </div>
              <pre className="overflow-x-auto rounded border border-border bg-panel p-3 font-mono text-[0.72rem] leading-[1.55] text-fog">
{`* extracted by klt extract --deck sky130 (07-extract.spice)
.SUBCKT ota_5t_layout_0 N1 TAIL_A|TAIL_B VOUT vsubs
M$1 $2 $7 N1 vsubs nfet L=1U   W=6U  AS=2.52P AD=2.52P PS=12.84U PD=12.84U
M$2 N1 $8 TAIL_A|TAIL_B vsubs nfet L=0.5U W=8U AS=3.36P AD=3.36P PS=16.84U PD=16.84U
M$3 TAIL_A|TAIL_B $9 $3 vsubs nfet L=1U W=10U AS=4.2P AD=4.2P PS=20.84U PD=20.84U
M$4 $6 $10 VOUT vsubs nfet L=1U W=6U AS=2.52P AD=2.52P PS=12.84U PD=12.84U
M$5 VOUT $11 TAIL_A|TAIL_B vsubs nfet L=0.5U W=8U AS=3.36P AD=3.36P PS=16.84U PD=16.84U
.ENDS ota_5t_layout_0`}
              </pre>
            </div>
          )}

          {stage.id === "pex-field" && (
            <div className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  3D WEBGL ELECTROSTATIC FIELD &amp; RUST MoM EXTRACTION
                </span>
                <div className="flex gap-1.5">
                  {(["sky130-bandgap", "gf180-bandgap"] as const).map((slug) => (
                    <button
                      key={slug}
                      type="button"
                      onClick={() => setFieldBlock(slug)}
                      className={`rounded border px-2 py-0.5 font-mono text-[0.7rem] ${
                        fieldBlock === slug
                          ? "border-orange bg-orange/15 text-orange"
                          : "border-border bg-panel text-fog-dim hover:border-cyan hover:text-cyan"
                      }`}
                    >
                      {slug}
                    </button>
                  ))}
                </div>
              </div>
              <BlockFieldPanel
                exportUrl={`/blocks/${fieldBlock}/${fieldBlock}.em-export.json`}
                width={600}
                height={280}
                compact={true}
              />
              <p className="font-mono text-[0.72rem] text-fog-dim">
                OTA tail segment Rust MoM (<code>11-mom-tail-segment.gds</code>, 1,008 panels):{" "}
                <span className="text-cyan">C = 0.563 fF</span> ·{" "}
                <span className="text-cyan">L = 8.32 pH</span> ·{" "}
                <span className="text-orange">R = 304.8 &Omega;</span>. Drag 3D mesh above to orbit.
              </p>
            </div>
          )}

          {stage.id === "pvt-spice" && (
            <div className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  {showLiveWasmSpice
                    ? "LIVE IN-BROWSER WASM NGSPICE-45.2 ENGINE"
                    : "20-CORNER PVT SWEEP + POST-LAYOUT SPICE"}
                </span>
                <button
                  type="button"
                  onClick={() => setShowLiveWasmSpice((v) => !v)}
                  className={`rounded border px-2.5 py-1 font-mono text-[0.73rem] ${
                    showLiveWasmSpice
                      ? "border-cyan bg-cyan/15 text-cyan"
                      : "border-orange bg-orange/15 text-orange hover:border-cyan hover:text-cyan"
                  }`}
                >
                  {showLiveWasmSpice
                    ? "\u2190 Back to 20-corner OTA table"
                    : "\u25b6 Launch Live WASM ngspice-45.2"}
                </button>
              </div>

              {showLiveWasmSpice ? (
                <div className="rounded-[3px] border border-border bg-panel p-3">
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2 font-mono text-[0.74rem]">
                    <span className="text-orange">
                      Cell: sky130_fd_sc_hd__inv_1 (vendored BSIM4 tt/ss/ff decks)
                    </span>
                    <a href="/sky130_fd_sc_hd__inv_1/" className="text-cyan">
                      Full cell page &rarr;
                    </a>
                  </div>
                  <StimulusPlayground
                    slug="sky130_fd_sc_hd__inv_1"
                    signals={playgroundSignals}
                  />
                </div>
              ) : (
                <>
                  <table className="w-full border-collapse font-mono text-[0.77rem]">
                    <thead>
                      <tr className="border-b border-border text-left text-fog-dim">
                        <th className="py-1.5 pr-2">Metric</th>
                        <th className="py-1.5 pr-2">Target</th>
                        <th className="py-1.5 pr-2">Worst Measured</th>
                        <th className="py-1.5">Worst Corner</th>
                      </tr>
                    </thead>
                    <tbody className="text-fog">
                      <tr className="border-b border-border/50">
                        <td className="py-1.5 pr-2 text-cyan">gain_db</td>
                        <td className="py-1.5 pr-2">&ge; 30 dB</td>
                        <td className="py-1.5 pr-2 text-orange">37.50 dB (+7.50)</td>
                        <td className="py-1.5 text-fog-dim">sf / 1.620V / 125C</td>
                      </tr>
                      <tr className="border-b border-border/50">
                        <td className="py-1.5 pr-2 text-cyan">ugf</td>
                        <td className="py-1.5 pr-2">&ge; 5.0 MHz</td>
                        <td className="py-1.5 pr-2 text-orange">21.83 MHz (+16.8)</td>
                        <td className="py-1.5 text-fog-dim">ss / 1.620V / 125C</td>
                      </tr>
                      <tr className="border-b border-border/50">
                        <td className="py-1.5 pr-2 text-cyan">pm_deg</td>
                        <td className="py-1.5 pr-2">&ge; 60&deg;</td>
                        <td className="py-1.5 pr-2 text-orange">85.74&deg; (+25.7&deg;)</td>
                        <td className="py-1.5 text-fog-dim">ss / 1.980V / &minus;40C</td>
                      </tr>
                      <tr className="border-b border-border/50">
                        <td className="py-1.5 pr-2 text-cyan">isup_ua</td>
                        <td className="py-1.5 pr-2">&le; 60 &mu;A</td>
                        <td className="py-1.5 pr-2 text-orange">39.22 &mu;A (+20.8)</td>
                        <td className="py-1.5 text-fog-dim">sf / 1.980V / 125C</td>
                      </tr>
                      <tr>
                        <td className="py-1.5 pr-2 text-cyan">post-extract</td>
                        <td className="py-1.5 pr-2">6 / 6 corners</td>
                        <td className="py-1.5 pr-2 text-cyan">PASS (0.0% &Delta;)</td>
                        <td className="py-1.5 text-fog-dim">07-extract.spice</td>
                      </tr>
                    </tbody>
                  </table>
                  <p className="font-mono text-[0.73rem] text-fog-dim">
                    Click <span className="text-orange">Launch Live WASM ngspice-45.2</span> above to
                    edit supply, slew, load cap, and corner and re-simulate live in WebAssembly.
                  </p>
                </>
              )}
            </div>
          )}

          {stage.id === "signoff" && (
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-border pb-2">
                <span className="font-mono text-[0.78rem] text-cyan">
                  CLOSED-LOOP SIGNOFF SCORECARD · S1 &rarr; S12
                </span>
                <span className="rounded border border-cyan bg-cyan/15 px-2 py-0.5 font-mono text-[0.72rem] font-semibold text-cyan">
                  ALL GATES MET
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2 font-mono text-[0.76rem] sm:grid-cols-3">
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.65rem] text-fog-dim uppercase">S1–S5 Spec &amp; Size</span>
                  <span className="text-cyan">CONVERGED</span>
                  <span className="block text-[0.7rem] text-fog-dim">kb:five-transistor-ota</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.65rem] text-fog-dim uppercase">S7 Layout Stream</span>
                  <span className="text-cyan">4 / 4 NETS</span>
                  <span className="block text-[0.7rem] text-fog-dim">7.02 &times; 17.54 &mu;m</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.65rem] text-fog-dim uppercase">S8 Sky130 DRC</span>
                  <span className="text-cyan">0 VIOLATIONS</span>
                  <span className="block text-[0.7rem] text-fog-dim">schema_version 2</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.65rem] text-fog-dim uppercase">S8–S9 Extract/LVS</span>
                  <span className="text-cyan">MATCH (5/5)</span>
                  <span className="block text-[0.7rem] text-fog-dim">12/12 nets · 4/4 pins</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.65rem] text-fog-dim uppercase">S10–S11 PVT + MoM</span>
                  <span className="text-cyan">20/20 · 18/18</span>
                  <span className="block text-[0.7rem] text-fog-dim">1,008-panel Rust MoM</span>
                </div>
                <div className="rounded border border-border bg-panel p-2.5">
                  <span className="block text-[0.65rem] text-fog-dim uppercase">S12 Provenance</span>
                  <span className="text-orange">SHA-256 PINNED</span>
                  <span className="block text-[0.7rem] text-fog-dim">0 leaked host paths</span>
                </div>
              </div>
              <p className="font-mono text-[0.73rem] text-fog-dim">
                Every committed envelope under <code>examples/design-pipeline/</code> is gated in CI
                by <code>klt env-provenance lint-envelope</code>.
              </p>
            </div>
          )}
        </div>

        {/* RIGHT PANE: Headless CLI invocation + JSON contract receipt */}
        <div className="flex flex-col gap-3 lg:col-span-5">
          <div className="rounded-[3px] border border-border bg-night p-3.5">
            <div className="mb-1.5 flex items-center justify-between font-mono text-[0.7rem] text-fog-dim uppercase">
              <span>Headless CLI Invocation</span>
              <span className="text-orange">batch mode · zero GUI</span>
            </div>
            <pre className="overflow-x-auto font-mono text-[0.75rem] leading-[1.6] text-cyan">
              {stage.cliCommand}
            </pre>
          </div>

          <div className="flex flex-1 flex-col rounded-[3px] border border-border bg-night p-3.5">
            <div className="mb-1.5 flex items-center justify-between font-mono text-[0.7rem] text-fog-dim uppercase">
              <span>JSON Contract Receipt</span>
              <span className="text-cyan">{stage.artifactFile}</span>
            </div>
            <pre className="max-h-[18rem] flex-1 overflow-auto font-mono text-[0.73rem] leading-[1.55] text-fog">
              {stage.jsonReceipt}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
}
