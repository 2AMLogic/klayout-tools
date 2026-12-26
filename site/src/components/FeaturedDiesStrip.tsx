import { useState } from "react";
import type { Layout } from "@/data/types";
import { GdsViewer } from "@/components/layout";
import { blockAssetUrl } from "@/lib/blockAssets";
import { selectFeaturedLayouts, type FeaturedDieSpec } from "@/lib/gallery";
import { layerNamesFromRenders, resolveViewerPdkFamily } from "@/lib/gds/layerNames";

export interface FeaturedDiesStripProps {
  layouts: readonly Layout[];
}

export function FeaturedDiesStrip({ layouts }: FeaturedDiesStripProps) {
  const featured = selectFeaturedLayouts(layouts);
  const [inspectTarget, setInspectTarget] = useState<{
    layout: Layout;
    spec: FeaturedDieSpec;
  } | null>(null);

  if (featured.length === 0) return null;

  const activeLayout = inspectTarget?.layout;
  const activeUrl =
    activeLayout?.downloadable && activeLayout.layout_file
      ? blockAssetUrl(activeLayout.slug, activeLayout.layout_file)
      : undefined;

  return (
    <div
      data-testid="featured-dies-strip"
      aria-label="Featured Dies & Macros"
      className="mt-5 mb-7 rounded-[3px] border border-border bg-panel p-4"
    >
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="font-mono text-[0.95rem] text-orange">
          Featured Dies &amp; Macros
        </h3>
        <span className="font-mono text-[0.73rem] text-fog-dim">
          5 open PDKs · 7 nm FinFET, 130 nm CMOS/SiGe, 180 nm BCD · 1-click browser GDS inspection
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
        {featured.map(({ layout, spec }) => {
          const overview = layout.renders?.overview;
          const thumbSrc = overview
            ? `/blocks/${layout.slug}/${overview.replace(/^\.?\//, "")}`
            : "/placeholder-layout.svg";
          const canInspect = layout.downloadable === true && layout.layout_file !== undefined;

          return (
            <div
              key={layout.slug}
              className="flex flex-col justify-between overflow-hidden rounded-[3px] border border-border bg-night hover:border-cyan"
            >
              <a
                href={`/${layout.slug}/`}
                className="block no-underline focus-visible:outline-none"
              >
                <div className="relative aspect-16/10 overflow-hidden bg-night p-1.5">
                  <img
                    src={thumbSrc}
                    alt={`Overview die render of ${layout.name}`}
                    loading="lazy"
                    decoding="async"
                    className="block h-full w-full object-contain"
                  />
                  <span className="absolute top-2 left-2 rounded border border-border bg-night/90 px-1.5 py-0.5 font-mono text-[0.65rem] text-cyan">
                    {spec.nodeBadge}
                  </span>
                </div>
                <div className="px-3 pt-2.5 pb-2">
                  <p className="font-mono text-[0.86rem] font-semibold text-fog">
                    {layout.slug}
                  </p>
                  <p className="mt-0.5 text-[0.76rem] leading-snug text-fog-dim">
                    {spec.headline}
                  </p>
                  <p className="mt-1.5 font-mono text-[0.68rem] text-fog-dim">
                    {layout.layer_count !== undefined && `${layout.layer_count}L`}
                    {layout.cell_count !== undefined &&
                      ` · ${layout.cell_count.toLocaleString()}C`}
                    {layout.instance_count !== undefined &&
                      layout.instance_count > 0 &&
                      ` · ${layout.instance_count.toLocaleString()}I`}
                    {layout.em_export_file && " · 3D FEM"}
                    {layout.signals && " · PVT"}
                  </p>
                </div>
              </a>

              <div className="flex items-center justify-between border-t border-border px-3 py-2">
                {canInspect ? (
                  <button
                    type="button"
                    onClick={() => setInspectTarget({ layout, spec })}
                    aria-label={`Inspect GDS for featured block ${layout.slug}`}
                    className="rounded border border-orange/80 bg-panel px-2 py-0.5 font-mono text-[0.7rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
                  >
                    Inspect GDS
                  </button>
                ) : (
                  <span className="font-mono text-[0.7rem] text-fog-dim">Metadata</span>
                )}
                <a
                  href={`/${layout.slug}/`}
                  className="font-mono text-[0.7rem] text-cyan no-underline hover:underline"
                >
                  Open bench &rarr;
                </a>
              </div>
            </div>
          );
        })}
      </div>

      {activeLayout && activeUrl && (
        <GdsViewer
          isOpen={true}
          onClose={() => setInspectTarget(null)}
          fileUrl={activeUrl}
          pdkFamily={resolveViewerPdkFamily(activeLayout.slug, activeLayout.pdk, { quiet: true })}
          layerNames={layerNamesFromRenders(activeLayout.renders)}
          displayName={activeLayout.name || activeLayout.slug}
          subtitle={inspectTarget?.spec.headline}
        />
      )}
    </div>
  );
}
