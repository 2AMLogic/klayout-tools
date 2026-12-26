import { renderToString } from "react-dom/server";
import { App, type PageData } from "./App";
import { loadLayouts } from "./data/loadLayouts";
import { getBuildSha, commitUrl } from "./data/buildInfo";
import type { Layout } from "./data/types";
import type { FooterProps } from "./components/Footer";
import { cleanCopy } from "./lib/utils";

/**
 * Server-only entry point (issue #92 migration from Astro).
 *
 * Imported two ways, both Node-only / never bundled into the browser build:
 *   - `scripts/prerender.mjs` loads this module via a Vite SSR build to
 *     render every route to static HTML at `npm run build` time.
 *   - `vite.config.ts`'s dev middleware calls `server.ssrLoadModule` on this
 *     same file so `npm run dev` serves real (HMR'd) content instead of a
 *     placeholder.
 */
const REPO_URL = "https://github.com/2AMLogic/klayout-tools";
const SITE_ORIGIN = "https://klayout-tools.org";

export function getLayouts(): Layout[] {
  return loadLayouts();
}

export function getFooterProps(): FooterProps {
  const build = getBuildSha();
  return {
    repoUrl: REPO_URL,
    buildSha: build.sha,
    buildUrl: commitUrl(REPO_URL, build),
    year: new Date().getFullYear(),
  };
}

export function renderPage(data: PageData): string {
  return renderToString(<App data={data} />);
}

export const INDEX_META = {
  title: "klayout-tools · IC layout for AI agents",
  description:
    "Agent-native IC design on open PDKs: headless schematic, SPICE, GDSII layout, DRC/LVS, 3D PEX, and place-and-route via the klt CLI and MCP server.",
  canonicalUrl: `${SITE_ORIGIN}/`,
  ogImage: `${SITE_ORIGIN}/og.png`,
};

export function detailMeta(layout: Layout): {
  title: string;
  description?: string;
  canonicalUrl: string;
  ogImage: string;
} {
  const renders = layout.renders;
  const primaryRender = renders ? renders["overview"] ?? Object.values(renders)[0] : undefined;
  const ogImage = primaryRender
    ? `${SITE_ORIGIN}/blocks/${layout.slug}/${primaryRender.replace(/^\.?\//, "")}`
    : `${SITE_ORIGIN}/og.png`;

  return {
    title: `${layout.name} · klayout-tools`,
    description: layout.description ? cleanCopy(layout.description) : undefined,
    canonicalUrl: `${SITE_ORIGIN}/${layout.slug}/`,
    ogImage,
  };
}
