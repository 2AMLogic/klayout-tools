import { Suspense, lazy, useEffect, useMemo, useState } from "react";
import type { KeyboardEvent } from "react";
import type { Layout } from "@/data/types";
import { Table, TableBody, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { WaveformViewer } from "@/components/waveform";
import { StimulusPlayground, isPlaygroundEligible } from "@/components/playground";
import { GdsViewer } from "@/components/layout";
import { BlockFieldPanel } from "@/components/field";
import { layerNamesFromRenders, resolveViewerPdkFamily } from "@/lib/gds/layerNames";
import { blockAssetUrl } from "@/lib/blockAssets";
import { renderInlineMarkdown } from "@/lib/inlineMarkdown";

const GdsCanvas = lazy(() => import("@/components/layout/GdsCanvas"));

/**
 * Inline workbench auto-load threshold (issue #11073): a detail page fetches
 * and parses its GDS stream on arrival only when the stream is at or below
 * this size. Larger streams, and streams whose size is unknown, render a
 * click-to-load button instead, so a visitor never downloads a multi-MiB
 * file before asking for it.
 */
export const INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES = 2 * 1024 * 1024;

const BYTES_PER_MIB = 1024 * 1024;

function formatStreamSize(bytes: number): string {
  return `${(bytes / BYTES_PER_MIB).toFixed(1)} MiB`;
}

export interface DetailPageProps {
  layout: Layout;
}

const STATUS_BORDER_CLASS: Record<Layout["status"], string> = {
  ok: "border-cyan-dim/70 bg-cyan/10 text-cyan",
  partial: "border-orange-dim/70 bg-orange/10 text-orange",
  no_artifacts: "border-border bg-night text-fog-dim",
  "in design — simulation evidence": "border-cyan-dim/70 bg-cyan/10 text-cyan",
};

function formatStatusLabel(status: Layout["status"]): string {
  if (status === "in design — simulation evidence") {
    return "in design · simulation evidence";
  }
  return status;
}

function formatRenderLabel(id: string): string {
  if (id === "overview") return "Overview";
  if (id === "center_crop") return "Zoomed crop";
  const layerMatch = /^layer_(-?\d+)_(-?\d+)$/.exec(id);
  if (layerMatch) return `Layer ${layerMatch[1]}/${layerMatch[2]}`;
  return id;
}

export function DetailPage({ layout }: DetailPageProps) {
  const displayName = layout.name;
  const isPreLayout = layout.status === "in design — simulation evidence";
  const isBuilt = layout.status !== "no_artifacts" && !isPreLayout;

  const [isViewerOpen, setIsViewerOpen] = useState(false);
  const [isInlineWorkbenchRequested, setIsInlineWorkbenchRequested] = useState(false);
  const [isClient, setIsClient] = useState(false);

  useEffect(() => {
    setIsClient(true);
  }, []);

  const allRenderEntries = Object.entries(layout.renders ?? {});
  const overviewRender = allRenderEntries.find(([id]) => id === "overview");
  const otherRenderEntries = allRenderEntries
    .filter(([id]) => id !== "overview")
    .sort(([a], [b]) => formatRenderLabel(a).localeCompare(formatRenderLabel(b)));

  type Row = { label: string; value: string };
  const rows: Row[] = [];
  if (layout.layer_count !== undefined) {
    rows.push({ label: "Layers", value: `${layout.layer_count}` });
  }
  if (layout.cell_count !== undefined) {
    rows.push({ label: "Cells", value: `${layout.cell_count}` });
  }
  if (layout.instance_count !== undefined) {
    rows.push({ label: "Instances", value: `${layout.instance_count}` });
  }
  if (layout.drc?.deck !== undefined) {
    rows.push({ label: "DRC Deck", value: layout.drc.deck });
  }
  if (layout.drc?.status !== undefined) {
    rows.push({ label: "DRC Status", value: layout.drc.status });
  }
  if (layout.drc?.violation_count !== undefined) {
    rows.push({ label: "DRC Violations", value: `${layout.drc.violation_count}` });
  }

  const canDownload = layout.downloadable === true && layout.layout_file !== undefined;
  const layoutFileUrl = canDownload
    ? blockAssetUrl(layout.slug, layout.layout_file as string)
    : undefined;
  const canView = canDownload && layoutFileUrl !== undefined;
  const layoutFileBytes = layout.layout_file_bytes;
  const autoLoadInlineWorkbench =
    layoutFileBytes !== undefined && layoutFileBytes <= INLINE_WORKBENCH_AUTO_LOAD_MAX_BYTES;
  const showInlineCanvas = autoLoadInlineWorkbench || isInlineWorkbenchRequested;
  const viewerPdkFamily = useMemo(
    () => (canView ? resolveViewerPdkFamily(layout.slug, layout.pdk) : undefined),
    [canView, layout.slug, layout.pdk],
  );
  const viewerLayerNames = useMemo(
    () => (canView ? layerNamesFromRenders(layout.renders) : undefined),
    [canView, layout.renders],
  );
  const openViewer = () => setIsViewerOpen(true);
  const handleViewerKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openViewer();
    }
  };

  return (
    <main className="mx-auto w-full max-w-[72rem] flex-1 px-5 pt-5 pb-12">
      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[0.8rem]">
        <a href="/#gallery" className="no-underline hover:underline">
          &larr; Back to Silicon Gallery
        </a>
        {canView && (
          <button
            type="button"
            onClick={openViewer}
            className="rounded-[3px] border border-orange bg-panel px-2.5 py-1 font-mono text-[0.75rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
          >
            Fullscreen GDS viewer
          </button>
        )}
      </div>

      <header className="mt-4 rounded-[3px] border border-border bg-night-900 px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="font-mono text-[1.35rem] font-semibold break-words text-fog">
              {displayName}
            </h1>
            <span
              className={`inline-block rounded-[3px] border px-2 py-0.5 font-mono text-[0.7rem] tracking-[0.04em] uppercase ${STATUS_BORDER_CLASS[layout.status]}`}
            >
              {formatStatusLabel(layout.status)}
            </span>
          </div>
          {layout.source && (
            <p className="font-mono text-[0.75rem] text-fog-dim">
              Source:{" "}
              <a href={`https://github.com/${layout.source.repo}`}>{layout.source.repo}</a>
              {" @ "}
              {layout.source.ref.slice(0, 12)}
            </p>
          )}
        </div>
        {layout.description && (
          <p className="mt-1.5 text-[0.88rem] leading-[1.55] text-fog-dim">
            {renderInlineMarkdown(layout.description, layout.source)}
          </p>
        )}
        {layout.slug !== displayName && (
          <p className="mt-1 font-mono text-[0.74rem] text-fog-dim">{layout.slug}</p>
        )}
      </header>

      {isPreLayout && (
        <p className="mt-4 rounded-[3px] border border-l-[3px] border-border border-l-cyan bg-panel px-4 py-3 text-[0.86rem] text-fog-dim">
          This block is still in design (no layout exists yet). The specification and
          signals below are simulation evidence from the source repo, not extracted
          silicon.
        </p>
      )}
      {!isBuilt && !isPreLayout && (
        <p className="mt-4 rounded-[3px] border border-l-[3px] border-border border-l-fog-dim bg-panel px-4 py-3 text-[0.86rem] text-fog-dim">
          This block has not been built yet: no renders, metrics, or downloads are
          available.
        </p>
      )}

      {/* Prominent inline live GDSII workbench right at the top when available */}
      {canView && layoutFileUrl && (
        <section
          aria-label="Interactive GDS Layout"
          data-testid="detail-inline-gds"
          className="mt-5 rounded-[3px] border border-border bg-panel p-3.5"
        >
          <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
            <div className="flex flex-wrap items-center gap-2 font-mono text-[0.78rem]">
              <span className="font-semibold text-orange uppercase">
                Live GDSII Workbench
              </span>
              <span className="text-fog-dim">·</span>
              <code className="text-cyan">{layout.layout_file}</code>
            </div>
            <div className="flex flex-wrap items-center gap-2 font-mono text-[0.73rem]">
              <a
                href={layoutFileUrl}
                download
                className="rounded-[3px] border border-border bg-night px-2.5 py-0.5 text-fog no-underline hover:border-cyan hover:text-cyan"
              >
                Download .gds
              </a>
              <button
                type="button"
                onClick={openViewer}
                className="rounded-[3px] border border-orange-dim bg-night px-2.5 py-0.5 text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
              >
                Expand fullscreen
              </button>
            </div>
          </div>
          <div className="flex h-[25rem] flex-col">
            {showInlineCanvas ? (
              isClient ? (
                <Suspense
                  fallback={
                    <p className="m-auto font-mono text-[0.8rem] text-fog-dim">
                      Loading {layout.layout_file} stream…
                    </p>
                  }
                >
                  <GdsCanvas
                    fileUrl={layoutFileUrl}
                    displayName={displayName}
                    pdkFamily={viewerPdkFamily}
                    layerNames={viewerLayerNames}
                    allowPdkSwitch={true}
                  />
                </Suspense>
              ) : (
                <p className="m-auto font-mono text-[0.8rem] text-fog-dim">
                  Interactive client-side GDSII canvas ({layout.layout_file})
                </p>
              )
            ) : (
              <div className="m-auto flex flex-col items-center gap-2 text-center">
                <button
                  type="button"
                  onClick={() => setIsInlineWorkbenchRequested(true)}
                  className="rounded-[3px] border border-orange bg-night px-3.5 py-2 font-mono text-[0.82rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
                >
                  {layoutFileBytes !== undefined
                    ? `Load ${formatStreamSize(layoutFileBytes)} stream`
                    : "Load GDS stream"}
                </button>
                <p className="font-mono text-[0.75rem] text-fog-dim">
                  This stream is fetched only on request.
                </p>
              </div>
            )}
          </div>
        </section>
      )}

      {layout.spec_summary && (
        <section aria-label="Specification" className="mt-7">
          <h2 className="mb-3 font-mono text-[1rem] text-cyan">Specification</h2>
          {layout.spec_summary.status_note && (
            <p className="mb-2.5 text-[0.84rem] text-fog-dim">
              {renderInlineMarkdown(layout.spec_summary.status_note, layout.source)}
            </p>
          )}
          <Table>
            <TableBody>
              {layout.spec_summary.rows.map((row) => (
                <TableRow key={row.parameter}>
                  <TableHead>{renderInlineMarkdown(row.parameter, layout.source)}</TableHead>
                  <TableCell>
                    {renderInlineMarkdown(row.target, layout.source)}
                    {row.stretch && (
                      <span className="text-fog-dim">
                        {" "}
                        · stretch: {renderInlineMarkdown(row.stretch, layout.source)}
                      </span>
                    )}
                    {row.corner_binding && (
                      <span className="block text-[0.8rem] text-fog-dim">
                        {renderInlineMarkdown(row.corner_binding, layout.source)}
                      </span>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </section>
      )}

      {layout.schematic && (
        <section aria-label="Schematic" className="mt-7">
          <h2 className="mb-3 font-mono text-[1rem] text-cyan">Schematic</h2>
          <figure className="overflow-hidden rounded-[3px] border border-border bg-panel">
            <img
              src={blockAssetUrl(layout.slug, layout.schematic.path)}
              alt={`Schematic diagram of ${displayName}`}
              loading="lazy"
              decoding="async"
              className="block w-full bg-night object-contain"
            />
          </figure>
          <p className="mt-2 font-mono text-[0.76rem] text-fog-dim">
            {renderInlineMarkdown(layout.schematic.provenance, layout.source)}
          </p>
        </section>
      )}

      <section aria-label="Renders" className="mt-7">
        <h2 className="mb-3 font-mono text-[1rem] text-cyan">Renders</h2>
        {canView && (
          <p className="mb-3 text-[0.8rem] text-fog-dim">
            Click a render to open an interactive, pan/zoom viewer of the actual GDS.
          </p>
        )}
        {overviewRender || otherRenderEntries.length > 0 ? (
          <>
            {overviewRender && (
              <figure
                className={`group relative overflow-hidden rounded-[3px] border border-border bg-panel ${canView ? "cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan" : ""}`}
                {...(canView
                  ? {
                      role: "button",
                      tabIndex: 0,
                      "aria-label": `Open interactive viewer for the overview render of ${displayName}`,
                      onClick: openViewer,
                      onKeyDown: handleViewerKeyDown,
                    }
                  : {})}
              >
                <img
                  src={blockAssetUrl(layout.slug, overviewRender[1])}
                  alt={`Overview render of ${displayName}`}
                  loading="lazy"
                  decoding="async"
                  className="block max-h-[26rem] w-full bg-night object-contain"
                />
                {canView && (
                  <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-night/75 font-mono text-[0.82rem] text-fog opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100">
                    Click to explore fullscreen &rarr;
                  </span>
                )}
                <figcaption className="border-t border-border px-2.5 py-1.5 text-center font-mono text-[0.74rem] text-fog-dim">
                  {formatRenderLabel(overviewRender[0])}
                </figcaption>
              </figure>
            )}
            {otherRenderEntries.length > 0 && (
              <div className="mt-3.5 grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-3">
                {otherRenderEntries.map(([id, relPath]) => (
                  <figure
                    key={id}
                    className={`group relative overflow-hidden rounded-[3px] border border-border bg-panel ${canView ? "cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan" : ""}`}
                    {...(canView
                      ? {
                          role: "button",
                          tabIndex: 0,
                          "aria-label": `Open interactive viewer for the ${formatRenderLabel(id)} render of ${displayName}`,
                          onClick: openViewer,
                          onKeyDown: handleViewerKeyDown,
                        }
                      : {})}
                  >
                    <img
                      src={blockAssetUrl(layout.slug, relPath)}
                      alt={`${formatRenderLabel(id)} render of ${displayName}`}
                      loading="lazy"
                      decoding="async"
                      className="block aspect-4/3 w-full bg-night object-contain"
                    />
                    {canView && (
                      <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-night/75 font-mono text-[0.74rem] text-fog opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100">
                        Click to explore &rarr;
                      </span>
                    )}
                    <figcaption className="border-t border-border px-2.5 py-1.5 text-center font-mono text-[0.74rem] text-fog-dim">
                      {formatRenderLabel(id)}
                    </figcaption>
                  </figure>
                ))}
              </div>
            )}
          </>
        ) : (
          <p className="text-fog-dim">No renders yet.</p>
        )}
      </section>

      <section aria-label="Metrics" className="mt-7">
        <h2 className="mb-3 font-mono text-[1rem] text-cyan">Metrics</h2>
        {rows.length > 0 ? (
          <Table>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.label}>
                  <TableHead>{row.label}</TableHead>
                  <TableCell>{row.value}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <p className="text-fog-dim">No metrics available.</p>
        )}
      </section>

      {layout.signals !== undefined && (
        <section aria-label="Signals" className="mt-7">
          <h2 className="mb-3 font-mono text-[1rem] text-cyan">Signals</h2>
          {isPlaygroundEligible(layout.slug) ? (
            <StimulusPlayground slug={layout.slug} signals={layout.signals} />
          ) : (
            <WaveformViewer slug={layout.slug} signals={layout.signals} />
          )}
        </section>
      )}

      {layout.em_export_file !== undefined && (
        <section aria-label="3D Electrostatic Field" className="mt-7">
          <h2 className="mb-2 font-mono text-[1rem] text-cyan">
            3D Electrostatic Coupling Field
          </h2>
          <p className="mb-3.5 text-[0.84rem] text-fog-dim">
            Solved directly from a parallel routed metal bundle extracted out of this
            block&rsquo;s committed GDSII layout. Drag to orbit in 3D WebGL; scroll to
            zoom.
          </p>
          <BlockFieldPanel
            exportUrl={blockAssetUrl(layout.slug, layout.em_export_file)}
            width={680}
            height={380}
          />
        </section>
      )}

      <section aria-label="Downloads" className="mt-7">
        <h2 className="mb-3 font-mono text-[1rem] text-cyan">Downloads</h2>
        {canDownload && layoutFileUrl ? (
          <ul className="flex list-none flex-wrap gap-2.5 p-0">
            <li>
              <a
                href={blockAssetUrl(layout.slug, layout.layout_file as string)}
                download
                className="inline-block rounded-[3px] border border-border bg-panel px-3.5 py-2 font-mono text-[0.82rem] text-fog no-underline hover:border-cyan focus-visible:border-cyan focus-visible:outline-none"
              >
                Layout ({layout.layout_file})
              </a>
            </li>
            <li>
              <button
                type="button"
                onClick={openViewer}
                className="inline-block rounded-[3px] border border-border bg-panel px-3.5 py-2 font-mono text-[0.82rem] text-fog hover:border-cyan focus-visible:border-cyan focus-visible:outline-none"
              >
                View in browser
              </button>
            </li>
          </ul>
        ) : (
          <p className="text-fog-dim">No download available.</p>
        )}
      </section>

      <footer className="mt-10 border-t border-border pt-5 font-mono text-[0.82rem]">
        <a href="/">&larr; Back to gallery</a>
      </footer>

      {canView && layoutFileUrl && (
        <GdsViewer
          isOpen={isViewerOpen}
          onClose={() => setIsViewerOpen(false)}
          fileUrl={layoutFileUrl}
          pdkFamily={viewerPdkFamily}
          layerNames={viewerLayerNames}
          displayName={displayName}
        />
      )}
    </main>
  );
}
