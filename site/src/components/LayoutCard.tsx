import { useMemo, useState } from "react";
import type { Layout, LayoutStatus } from "@/data/types";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardTitle, CardDescription } from "@/components/ui/card";
import { GdsViewer } from "@/components/layout";
import { blockAssetUrl } from "@/lib/blockAssets";
import { layerNamesFromRenders, resolveViewerPdkFamily } from "@/lib/gds/layerNames";

/**
 * LayoutCard — one gallery card per discovered block (ported from
 * `LayoutCard.astro` in issue #92's Astro -> React migration; originally
 * issue #63, upgraded with 1-click `Inspect GDS`).
 *
 * Renders a thumbnail (preferring the composite `overview` render, else the
 * first `renders` entry, falling back to a static placeholder), the block
 * `name` + `description`, an honest status chip driven by `Layout.status`
 * (omitted entirely for `"ok"` blocks), metric & verification badges, and a
 * direct 1-click `Inspect GDS` trigger whenever the block has a staged
 * downloadable layout stream.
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
        <div className="relative aspect-4/3 overflow-hidden bg-night">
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
          {status !== "ok" && (
            <Badge
              variant={STATUS_BADGE_VARIANT[status]}
              className="absolute top-2.5 right-2.5 backdrop-blur-sm"
            >
              {STATUS_LABEL[status]}
            </Badge>
          )}
        </div>

        <CardContent className="flex-1">
          <CardTitle>{displayName}</CardTitle>
          {layout.description && <CardDescription>{layout.description}</CardDescription>}

          <ul className="mt-1 flex flex-wrap gap-1.5">
            {layout.layer_count !== undefined && (
              <li>
                <Badge className="gap-1.5">
                  <span className="text-[0.64rem] tracking-wide text-fog-dim uppercase">
                    Layers
                  </span>
                  <span className="font-semibold text-fog">{layout.layer_count}</span>
                </Badge>
              </li>
            )}
            {layout.cell_count !== undefined && (
              <li>
                <Badge className="gap-1.5">
                  <span className="text-[0.64rem] tracking-wide text-fog-dim uppercase">
                    Cells
                  </span>
                  <span className="font-semibold text-fog">
                    {layout.cell_count.toLocaleString()}
                  </span>
                </Badge>
              </li>
            )}
            {layout.instance_count !== undefined && (
              <li>
                <Badge className="gap-1.5">
                  <span className="text-[0.64rem] tracking-wide text-fog-dim uppercase">
                    Instances
                  </span>
                  <span className="font-semibold text-fog">
                    {layout.instance_count.toLocaleString()}
                  </span>
                </Badge>
              </li>
            )}
            {layout.drc !== undefined && (
              <li>
                <Badge
                  variant={layout.drc.violation_count > 0 ? "warn" : "default"}
                  className="gap-1.5"
                >
                  <span className="text-[0.64rem] tracking-wide text-fog-dim uppercase">DRC</span>
                  <span className="font-semibold">
                    {layout.drc.status === "clean"
                      ? "clean"
                      : `${layout.drc.violation_count} violation${layout.drc.violation_count === 1 ? "" : "s"}`}
                  </span>
                </Badge>
              </li>
            )}
            {layout.em_export_file !== undefined && (
              <li>
                <Badge className="border-cyan/50 text-cyan">3D Field</Badge>
              </li>
            )}
            {layout.schematic !== undefined && (
              <li>
                <Badge className="border-border text-fog-dim">Schematic</Badge>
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

      {canInspectGds && layoutFileUrl && (
        <div className="flex items-center justify-between border-t border-border bg-night/60 px-4 py-2">
          <button
            type="button"
            onClick={() => setIsViewerOpen(true)}
            aria-label={`Inspect GDS for ${displayName}`}
            className="rounded border border-orange/80 bg-panel px-2.5 py-1 font-mono text-[0.73rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
          >
            Inspect GDS
          </button>
          <a
            href={href}
            className="font-mono text-[0.73rem] text-fog-dim no-underline hover:text-cyan"
          >
            Details &rarr;
          </a>
        </div>
      )}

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
