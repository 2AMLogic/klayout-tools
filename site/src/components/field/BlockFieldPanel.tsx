import { useEffect, useState } from "react";
import { FieldViewer } from "./FieldViewer";
import type { FieldFrame, FieldMesh } from "./types";

export interface EmExportDocument {
  schema_version: number;
  benchmark?: string;
  block?: string;
  mesh: FieldMesh;
  frames: FieldFrame[];
  capacitance?: {
    conductors: string[];
    matrix_farad: number[][];
  };
  provenance?: {
    geometry?: {
      source_block?: string;
      source_layer?: string;
      driven_conductor?: string;
      description?: string;
    };
    solve_parameters?: {
      length_um?: number;
      n_nodes?: number;
      n_tets?: number;
    };
  };
}

export interface BlockFieldPanelProps {
  /** Same-origin URL to a staged `<slug>.em-export.json` artifact. */
  exportUrl: string;
  /** Canvas width passed to `FieldViewer`. */
  width?: number;
  /** Canvas height passed to `FieldViewer`. */
  height?: number;
  /** Compact telemetry footer for inline bench embedding. */
  compact?: boolean;
}

type FetchState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; doc: EmExportDocument };

export function BlockFieldPanel({
  exportUrl,
  width = 640,
  height = 340,
  compact = false,
}: BlockFieldPanelProps) {
  const [state, setState] = useState<FetchState>({ status: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    setState({ status: "loading" });

    fetch(exportUrl, { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`${res.status} ${res.statusText || "request failed"}`);
        }
        return (await res.json()) as EmExportDocument;
      })
      .then((doc) => {
        if (cancelled) return;
        if (!doc?.mesh?.vertices || !Array.isArray(doc.frames)) {
          throw new Error("malformed em-export document");
        }
        setState({ status: "ready", doc });
      })
      .catch((err: unknown) => {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) return;
        setState({
          status: "error",
          message: err instanceof Error ? err.message : "failed to load 3D field export",
        });
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [exportUrl]);

  if (state.status === "loading") {
    return (
      <div
        data-testid="block-field-loading"
        className="flex min-h-[16rem] items-center justify-center rounded-[3px] border border-border bg-night p-6 font-mono text-[0.82rem] text-fog-dim"
      >
        Loading 3D FEM field mesh…
      </div>
    );
  }

  if (state.status === "error") {
    return (
      <div
        data-testid="block-field-error"
        className="rounded-[3px] border border-border bg-night p-4 font-mono text-[0.82rem] text-orange"
      >
        Could not load 3D field export ({state.message}).
      </div>
    );
  }

  const { doc } = state;
  const geom = doc.provenance?.geometry;
  const solve = doc.provenance?.solve_parameters;
  const cap = doc.capacitance;
  const drivenName = geom?.driven_conductor;
  const drivenIdx =
    cap && drivenName ? cap.conductors.indexOf(drivenName) : cap ? 0 : -1;
  const selfCapFf =
    cap && drivenIdx >= 0 && cap.matrix_farad[drivenIdx]?.[drivenIdx] !== undefined
      ? cap.matrix_farad[drivenIdx][drivenIdx] * 1e15
      : undefined;

  return (
    <div className="flex flex-col gap-3" data-testid="block-field-panel">
      <FieldViewer
        data={{ mesh: doc.mesh, frames: doc.frames }}
        width={width}
        height={height}
      />

      <div className="grid grid-cols-2 gap-2 rounded-[3px] border border-border bg-night p-3 font-mono text-[0.75rem] sm:grid-cols-4">
        <div>
          <span className="block text-[0.66rem] text-fog-dim uppercase">Layer</span>
          <span className="text-fog">{geom?.source_layer ?? "Metal1"}</span>
        </div>
        <div>
          <span className="block text-[0.66rem] text-fog-dim uppercase">3D Volumetric Solve</span>
          <span className="text-fog">
            {solve?.n_nodes ? `${solve.n_nodes.toLocaleString()} nodes` : `${doc.mesh.vertices.length.toLocaleString()} verts`}
            {solve?.n_tets ? ` · ${solve.n_tets.toLocaleString()} tets` : ""}
          </span>
        </div>
        <div>
          <span className="block text-[0.66rem] text-fog-dim uppercase">Driven Net</span>
          <span className="text-cyan">
            {drivenName ?? cap?.conductors[0] ?? "port 1"} (1.0 V)
          </span>
        </div>
        <div>
          <span className="block text-[0.66rem] text-fog-dim uppercase">Self Capacitance</span>
          <span className="text-orange">
            {selfCapFf !== undefined ? `${selfCapFf.toFixed(2)} fF` : "--"}
            {solve?.length_um ? ` (${solve.length_um.toFixed(1)} µm)` : ""}
          </span>
        </div>
      </div>

      {!compact && cap && cap.conductors.length > 0 && (
        <div className="overflow-x-auto rounded-[3px] border border-border bg-panel p-3">
          <p className="mb-2 font-mono text-[0.75rem] text-fog-dim">
            Extracted bundle capacitance matrix (fF) across {cap.conductors.join(", ")}:
          </p>
          <table className="w-full border-collapse font-mono text-[0.74rem]">
            <thead>
              <tr className="border-b border-border text-left text-fog-dim">
                <th className="py-1 pr-3">Net</th>
                {cap.conductors.map((name) => (
                  <th key={name} className="px-2 py-1 text-right">
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {cap.conductors.map((rowName, r) => (
                <tr key={rowName} className="border-b border-border/50 last:border-b-0">
                  <th className="py-1 pr-3 text-left text-cyan">{rowName}</th>
                  {cap.conductors.map((colName, c) => {
                    const valFf = (cap.matrix_farad[r]?.[c] ?? 0) * 1e15;
                    return (
                      <td
                        key={colName}
                        className={`px-2 py-1 text-right ${r === c ? "text-orange" : "text-fog"}`}
                      >
                        {valFf.toFixed(2)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
