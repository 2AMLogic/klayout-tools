import { useRef, useState } from "react";
import type { ChangeEvent, DragEvent } from "react";
import { GdsViewer } from "@/components/layout";
import { inferPdkFamilyFromName, type PdkFamily } from "@/lib/gds/layerNames";

interface ActiveInspection {
  displayName: string;
  fileUrl?: string;
  fileBuffer?: ArrayBuffer;
  pdkFamily?: PdkFamily;
  subtitle: string;
}

const SAMPLE_STREAMS: readonly {
  label: string;
  displayName: string;
  fileUrl: string;
  pdkFamily: PdkFamily;
}[] = [
  {
    label: "asap7-riscv-core.gds (421k inst)",
    displayName: "asap7-riscv-core",
    fileUrl: "/blocks/asap7-riscv-core/core_top.gds",
    pdkFamily: "asap7",
  },
  {
    label: "sky130-bandgap.gds",
    displayName: "sky130-bandgap",
    fileUrl: "/blocks/sky130-bandgap/bandgap_core_routed.gds",
    pdkFamily: "sky130",
  },
];

/**
 * Local client-side `.gds` dropzone and inspector trigger.
 *
 * Reads the dropped or selected `.gds` stream directly into an `ArrayBuffer`
 * in the browser and hands it to `GdsViewer` (`parseGds.ts` + `flattenGds.ts`
 * + 5 open-PDK `.lyp` palettes) with zero network upload.
 */
export function GdsDropInspector() {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [isDragActive, setIsDragActive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState<ActiveInspection | null>(null);

  async function inspectLocalFile(file: File) {
    setError(null);
    if (!file.name.toLowerCase().endsWith(".gds")) {
      setError("Select an uncompressed .gds stream file.");
      return;
    }
    try {
      const buffer = await file.arrayBuffer();
      setActive({
        displayName: file.name,
        fileBuffer: buffer,
        pdkFamily: inferPdkFamilyFromName(file.name),
        subtitle: "parsed 100% locally in your browser — zero upload",
      });
    } catch {
      setError("Could not read local .gds file.");
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragActive(false);
    const file = event.dataTransfer.files?.[0];
    if (file) {
      void inspectLocalFile(file);
    }
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file) {
      void inspectLocalFile(file);
    }
    event.target.value = "";
  }

  return (
    <div
      data-testid="gds-drop-inspector"
      onDragOver={(e) => {
        e.preventDefault();
        if (!isDragActive) setIsDragActive(true);
      }}
      onDragLeave={() => setIsDragActive(false)}
      onDrop={handleDrop}
      className={`mt-6 rounded-lg border px-4 py-3.5 ${
        isDragActive
          ? "border-orange bg-orange/10"
          : "border-border bg-panel"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[0.85rem] font-semibold text-orange">
              DROP ANY .GDS
            </span>
            <span className="rounded border border-cyan/50 bg-night px-2 py-0.5 font-mono text-[0.7rem] text-cyan">
              ZERO UPLOAD · LOCAL PARSER
            </span>
          </div>
          <p className="mt-1 text-[0.82rem] text-fog-dim">
            Parsed 100% locally in your browser — zero upload. Pan, zoom, and toggle layers with
            Sky130, GF180MCU, IHP SG13G2, SG13CMOS5L, and ASAP7 <code>.lyp</code> palettes.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={inputRef}
            type="file"
            accept=".gds"
            onChange={handleFileChange}
            className="sr-only"
            aria-label="Open local .gds file"
            data-testid="gds-file-input"
          />
          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            className="rounded-lg border border-orange bg-night px-3.5 py-1.5 font-mono text-[0.8rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
          >
            Inspect local .gds…
          </button>
          {SAMPLE_STREAMS.map((sample) => (
            <button
              key={sample.fileUrl}
              type="button"
              onClick={() => {
                setError(null);
                setActive({
                  displayName: sample.displayName,
                  fileUrl: sample.fileUrl,
                  pdkFamily: sample.pdkFamily,
                  subtitle: `5-PDK .lyp palette (${sample.pdkFamily}) · client-side GDSII engine`,
                });
              }}
              className="rounded-lg border border-border bg-night px-2.5 py-1.5 font-mono text-[0.75rem] text-fog-dim hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
            >
              {sample.label}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <p role="alert" className="mt-2 font-mono text-[0.78rem] text-orange">
          {error}
        </p>
      )}

      <GdsViewer
        isOpen={active !== null}
        onClose={() => setActive(null)}
        fileUrl={active?.fileUrl}
        fileBuffer={active?.fileBuffer}
        pdkFamily={active?.pdkFamily}
        displayName={active?.displayName ?? "local.gds"}
        subtitle={active?.subtitle}
        allowPdkSwitch={true}
      />
    </div>
  );
}
