import { useMemo, useState } from "react";
import type { Layout, LayoutStatus } from "@/data/types";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardTitle, CardDescription } from "@/components/ui/card";
import { GdsViewer } from "@/components/layout";
import { blockAssetUrl } from "@/lib/blockAssets";
import { pdkOf } from "@/lib/gallery";
import { layerNamesFromRenders, resolveViewerPdkFamily } from "@/lib/gds/layerNames";
import { renderInlineMarkdown } from "@/lib/inlineMarkdown";

/**
 * LayoutCard — compact hardware-instrument silicon die card.
 */
export interface LayoutCardProps {
  layout: Layout;
}

const STATUS_LABEL: Record<Exclude<LayoutStatus, "ok">, string> = {
  partial: "Partial",
  no_artifacts: "No artifacts",
  "in design — simulation evidence": "In design",
};

const STATUS_BADGE_VARIANT: Record<
  Exclude<LayoutStatus, "ok">,
  "partial" | "no-artifacts" | "in-design"
> = {
  partial: "partial",
  no_artifacts: "no-artifacts",
  "in design — simulation evidence": "in-design",
};

function thumbnailFor(l: Layout): { src: string; isPlaceholder: boolean } {
  const renders = l.renders;
  const firstEntry = renders ? renders["overview"] ?? Object.values(renders)[0] : undefined;
  if (firstEntry) {
    const rel = firstEntry.replace(/^\.?\//, "");
    return { src: `/blocks/${l.slug}/${rel}`, isPlaceholder: false };
  }
  return { src: "/placeholder-layout.svg", isPlaceholder: true };
}

export function LayoutCard({ layout }: LayoutCardProps) {
  const [isViewerOpen, setIsViewerOpen] = useState(false);
  const thumb = thumbnailFor(layout);
  const displayName = layout.name || layout.slug;
  const href = `/${layout.slug}/`;
  const status = layout.status;
  const pdk = pdkOf(layout);

  const canInspectGds = layout.downloadable === true && layout.layout_file !== undefined;
  const layoutFileUrl = canInspectGds
    ? blockAssetUrl(layout.slug, layout.layout_file as string)
    : undefined;
  const viewerPdkFamily = useMemo(
    () =>
      canInspectGds
        ? resolveViewerPdkFamily(layout.slug, layout.pdk, { quiet: true })
        : undefined,
    [canInspectGds, layout.slug, layout.pdk],
  );
  const viewerLayerNames = useMemo(
    () => (canInspectGds ? layerNamesFromRenders(layout.renders) : undefined),
    [canInspectGds, layout.renders],
  );

  return (
    <Card
      data-status={layout.status}
      className="h-full hover:border-cyan focus-within:border-cyan"
    >
      <a
        href={href}
        className="flex flex-1 flex-col no-underline focus-visible:outline-none"
      >
        <div className="relative aspect-16/10 overflow-hidden border-b border-border bg-night p-1">
          <img
            src={thumb.src}
            alt={
              thumb.isPlaceholder
                ? `No render available for ${displayName}`
                : `Render of ${displayName}`
            }
            loading="lazy"
            decoding="async"
            className={
              thumb.isPlaceholder
                ? "block h-full w-full object-cover"
                : "block h-full w-full object-contain"
            }
          />
          {pdk && (
            <span className="absolute top-1.5 left-1.5 rounded-[2px] border border-border bg-night px-1.5 py-0.5 font-mono text-[0.62rem] tracking-wider text-cyan uppercase">
              {pdk}
            </span>
          )}
          {status !== "ok" && (
            <Badge
              variant={STATUS_BADGE_VARIANT[status]}
              className="absolute top-1.5 right-1.5"
            >
              {STATUS_LABEL[status]}
            </Badge>
          )}
        </div>

        <CardContent className="flex-1">
          <CardTitle>{displayName}</CardTitle>
          {layout.description && (
            <CardDescription>
              {renderInlineMarkdown(layout.description, layout.source, { allowLinks: false })}
            </CardDescription>
          )}

          <ul className="mt-0.5 flex flex-wrap gap-1">
            {layout.layer_count !== undefined && (
              <li>
                <Badge className="gap-1">
                  <span className="text-[0.6rem] tracking-wide text-fog-dim uppercase">L</span>
                  <span className="font-semibold text-fog">{layout.layer_count}</span>
                </Badge>
              </li>
            )}
            {layout.cell_count !== undefined && (
              <li>
                <Badge className="gap-1">
                  <span className="text-[0.6rem] tracking-wide text-fog-dim uppercase">C</span>
                  <span className="font-semibold text-fog">
                    {layout.cell_count.toLocaleString()}
                  </span>
                </Badge>
              </li>
            )}
            {layout.instance_count !== undefined && (
              <li>
                <Badge className="gap-1">
                  <span className="text-[0.6rem] tracking-wide text-fog-dim uppercase">I</span>
                  <span className="font-semibold text-fog">
                    {layout.instance_count.toLocaleString()}
                  </span>
                </Badge>
              </li>
            )}
            {layout.drc !== undefined && (
              <li>
                <Badge
                  variant={layout.drc.violation_count > 0 ? "warn" : "ok"}
                  className="gap-1"
                >
                  <span className="text-[0.6rem] tracking-wide uppercase">DRC</span>
                  <span className="font-semibold">
                    {layout.drc.status === "clean"
                      ? "clean"
                      : `${layout.drc.violation_count}`}
                  </span>
                </Badge>
              </li>
            )}
            {layout.em_export_file !== undefined && (
              <li>
                <Badge variant="ok">3D Field</Badge>
              </li>
            )}
            {layout.schematic !== undefined && (
              <li>
                <Badge className="border-border text-fog-dim">SCH</Badge>
              </li>
            )}
            {layout.signals !== undefined && (
              <li>
                <Badge className="border-border text-fog-dim">PVT</Badge>
              </li>
            )}
          </ul>
        </CardContent>
      </a>

      <div className="flex items-center justify-between border-t border-border bg-night-900 px-3 py-1.5">
        {canInspectGds && layoutFileUrl ? (
          <button
            type="button"
            onClick={() => setIsViewerOpen(true)}
            aria-label={`Inspect GDS for ${displayName}`}
            className="rounded-[3px] border border-orange-dim bg-night px-2 py-0.5 font-mono text-[0.7rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
          >
            Inspect GDS
          </button>
        ) : (
          <span className="font-mono text-[0.68rem] text-fog-dim">Renders + metrics</span>
        )}
        <a
          href={href}
          className="font-mono text-[0.7rem] text-fog-dim no-underline hover:text-cyan"
        >
          Bench &rarr;
        </a>
      </div>

      {canInspectGds && layoutFileUrl && (
        <GdsViewer
          isOpen={isViewerOpen}
          onClose={() => setIsViewerOpen(false)}
          fileUrl={layoutFileUrl}
          pdkFamily={viewerPdkFamily}
          layerNames={viewerLayerNames}
          displayName={displayName}
        />
      )}
    </Card>
  );
}
