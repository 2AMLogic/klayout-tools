import { useState } from "react";
import type { Layout } from "@/data/types";
import { cliData } from "@/data/cliData";
import {
  hasRender,
  isCanary,
  pdkOf,
  pdksIn,
  sortLayoutsForGallery,
  type PdkFilter,
} from "@/lib/gallery";
import { LayoutCard } from "@/components/LayoutCard";
import { GdsDropInspector, TapeoutXrayBench } from "@/components/xray";

export interface IndexPageProps {
  layouts: Layout[];
}

const REPO = "https://github.com/2AMLogic/klayout-tools";
const PYPI = "https://pypi.org/project/klayout-tools/";
const SAMPLE = "sky130_fd_sc_hd__inv_1";
const SAMPLE_URL = `https://klayout-tools.org/blocks/${SAMPLE}/${SAMPLE}.gds`;
const INSTALL_CMD = "uv tool install klayout-tools";
const INITIAL_ALL_DIES = 12;

function formatUnrenderedStatus(status: Layout["status"]): string {
  if (status === "in design — simulation evidence") return "In design · sim evidence";
  if (status === "no_artifacts") return "No artifacts";
  if (status === "partial") return "Partial";
  return "Ready";
}

function evidenceSummary(l: Layout): string {
  const tags: string[] = [];
  if (l.spec_summary) tags.push("Spec");
  if (l.schematic) tags.push("Schematic");
  if (l.signals) tags.push("PVT Sim");
  if (l.drc) tags.push(`DRC ${l.drc.status}`);
  if (l.layout_file) tags.push("GDS");
  return tags.length > 0 ? tags.join(" · ") : "Stub";
}

export function IndexPage({ layouts }: IndexPageProps) {
  const [pdk, setPdk] = useState<PdkFilter>("all");
  const [showAllDies, setShowAllDies] = useState(false);
  const [showUnrendered, setShowUnrendered] = useState(false);
  const [copied, setCopied] = useState(false);

  const canaries = sortLayoutsForGallery(layouts.filter(isCanary));
  const corpus = layouts.filter((l) => !isCanary(l));
  const pdks = pdksIn(canaries);

  const pdkFiltered =
    pdk === "all" ? canaries : canaries.filter((l) => pdkOf(l) === pdk);
  const renderedDies = pdkFiltered.filter(hasRender);
  const unrenderedBlocks = pdkFiltered.filter((l) => !hasRender(l));

  const visibleDies =
    pdk === "all" && !showAllDies && renderedDies.length > INITIAL_ALL_DIES
      ? renderedDies.slice(0, INITIAL_ALL_DIES)
      : renderedDies;
  const hiddenRenderedCount = renderedDies.length - visibleDies.length;

  const { release, verb_count, mcp_tool_count, decks } = cliData;

  function handleCopyInstall() {
    if (typeof navigator !== "undefined" && navigator.clipboard) {
      void navigator.clipboard.writeText(INSTALL_CMD);
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  }

  const chipClass = (active: boolean) =>
    `rounded-[3px] border px-2 py-0.5 font-mono text-[0.72rem] uppercase focus-visible:outline-none ${
      active
        ? "border-orange bg-orange/15 font-semibold text-orange"
        : "border-border bg-night text-fog-dim hover:border-cyan hover:text-cyan focus-visible:border-cyan"
    }`;

  return (
    <main className="mx-auto w-full max-w-[78rem] flex-1 px-5 py-3.5">
      {/* Single-row instrument subtitle + install copy pill + release telemetry */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-[3px] border border-border bg-night-900 px-3 py-2">
        <div className="flex items-center gap-2">
          <h1 className="sr-only">klayout-tools</h1>
          <p className="text-[0.84rem] text-fog">
            Agent-native IC design: schematic, SPICE, GDS layout, DRC/LVS, PEX, and
            place-and-route
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 font-mono text-[0.72rem]">
          <button
            type="button"
            onClick={handleCopyInstall}
            aria-label="Copy install command"
            className="inline-flex items-center gap-2 rounded-[3px] border border-orange-dim bg-night px-2.5 py-0.5 font-mono text-[0.72rem] text-orange hover:border-cyan hover:text-cyan focus-visible:border-cyan focus-visible:outline-none"
          >
            <code>{INSTALL_CMD}</code>
            <span className="text-[0.65rem] tracking-wider text-fog-dim uppercase">
              {copied ? "COPIED" : "COPY"}
            </span>
          </button>
          <a
            href={PYPI}
            className="inline-block rounded-[3px] border border-border bg-night px-2 py-0.5 text-cyan no-underline hover:border-cyan"
            data-testid="release-badge"
          >
            v{release.version} on PyPI
          </a>
          <span className="rounded-[3px] border border-border bg-night px-2 py-0.5 text-fog-dim">
            {verb_count} verbs · {mcp_tool_count} MCP
          </span>
        </div>
      </div>

      {/* Compact 1-row local .GDS drop bar */}
      <div className="mt-2.5">
        <GdsDropInspector />
      </div>

      {/* Above-the-fold Visual Silicon Gallery */}
      <section
        id="gallery"
        aria-labelledby="gallery-heading"
        className="mt-3.5 scroll-mt-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[3px] border border-border bg-panel px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <h2
              id="gallery-heading"
              className="mr-1 font-mono text-[0.82rem] font-semibold tracking-wider text-orange uppercase"
            >
              Silicon Gallery
            </h2>
            {canaries.length > 0 && (
              <div
                role="group"
                aria-label="Filter by PDK"
                className="flex flex-wrap items-center gap-1.5"
              >
                {(["all", ...pdks] as const).map((p) => (
                  <button
                    key={p}
                    type="button"
                    aria-pressed={pdk === p}
                    className={chipClass(pdk === p)}
                    onClick={() => setPdk(p)}
                  >
                    {p === "all" ? "All" : p}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 font-mono text-[0.72rem] text-fog-dim">
            <span>
              <strong className="text-fog">{renderedDies.length}</strong> rendered{" "}
              {renderedDies.length === 1 ? "die" : "dies"}
            </span>
            {unrenderedBlocks.length > 0 && (
              <button
                type="button"
                aria-pressed={showUnrendered}
                onClick={() => setShowUnrendered((v) => !v)}
                className={`rounded-[3px] border px-2 py-0.5 font-mono text-[0.7rem] focus-visible:outline-none ${
                  showUnrendered
                    ? "border-cyan bg-cyan/15 text-cyan"
                    : "border-border bg-night text-fog-dim hover:border-cyan hover:text-cyan"
                }`}
              >
                + {unrenderedBlocks.length} netlist / unrendered
              </button>
            )}
            <a
              href="#xray"
              className="rounded-[3px] border border-border bg-night px-2 py-0.5 text-cyan no-underline hover:border-cyan"
            >
              Tapeout X-Ray &darr;
            </a>
          </div>
        </div>

        {layouts.length === 0 && (
          <p className="mt-3 font-mono text-[0.8rem] text-fog-dim">
            No blocks discovered. Add blocks under <code>blocks/</code> and run{" "}
            <code>klt layout-metrics</code> to populate data.
          </p>
        )}

        {canaries.length > 0 && renderedDies.length === 0 && (
          <p className="mt-3 font-mono text-[0.8rem] text-fog-dim">
            No rendered dies match this PDK filter
            {unrenderedBlocks.length > 0
              ? ` (${unrenderedBlocks.length} netlist / unrendered below).`
              : "."}
          </p>
        )}

        {visibleDies.length > 0 && (
          <ul
            role="list"
            className="mt-3 grid list-none grid-cols-1 gap-3 p-0 sm:grid-cols-2 lg:grid-cols-4"
          >
            {visibleDies.map((layout) => (
              <li key={layout.slug} className="flex">
                <div className="w-full">
                  <LayoutCard layout={layout} />
                </div>
              </li>
            ))}
          </ul>
        )}

        {pdk === "all" && renderedDies.length > INITIAL_ALL_DIES && (
          <div className="mt-2.5 flex justify-center">
            <button
              type="button"
              onClick={() => setShowAllDies((v) => !v)}
              className="w-full rounded-[3px] border border-border bg-panel px-3 py-1.5 font-mono text-[0.75rem] text-cyan hover:border-cyan focus-visible:border-cyan focus-visible:outline-none"
            >
              {showAllDies
                ? `Collapse to top ${INITIAL_ALL_DIES} flagship dies`
                : `Show all ${renderedDies.length} rendered silicon dies (+${hiddenRenderedCount} more)`}
            </button>
          </div>
        )}

        {unrenderedBlocks.length > 0 && (
          <details
            data-testid="unrendered-blocks-drawer"
            open={showUnrendered}
            onToggle={(e) => setShowUnrendered(e.currentTarget.open)}
            className="mt-2.5 rounded-[3px] border border-border bg-panel"
          >
            <summary className="cursor-pointer px-3 py-2 font-mono text-[0.75rem] text-fog-dim hover:text-cyan">
              + {unrenderedBlocks.length} netlist / unrendered block
              {unrenderedBlocks.length === 1 ? "" : "s"} (RTL &amp; simulation evidence,
              layout in progress)
            </summary>
            <div className="overflow-x-auto border-t border-border bg-night">
              <table className="w-full border-collapse font-mono text-[0.74rem]">
                <thead>
                  <tr className="border-b border-border bg-night-900 text-left text-fog-dim">
                    <th className="px-3 py-1.5">Block</th>
                    <th className="px-3 py-1.5">PDK</th>
                    <th className="px-3 py-1.5">Status</th>
                    <th className="px-3 py-1.5">Evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {unrenderedBlocks.map((b) => (
                    <tr
                      key={b.slug}
                      className="border-b border-border/60 last:border-b-0 hover:bg-panel/60"
                    >
                      <td className="px-3 py-1.5">
                        <a
                          href={`/${b.slug}/`}
                          className="text-cyan no-underline hover:underline"
                        >
                          {b.slug}
                        </a>
                      </td>
                      <td className="px-3 py-1.5 text-fog-dim uppercase">
                        {pdkOf(b) ?? "--"}
                      </td>
                      <td className="px-3 py-1.5 text-orange">
                        {formatUnrenderedStatus(b.status)}
                      </td>
                      <td className="px-3 py-1.5 text-fog-dim">{evidenceSummary(b)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}

        {corpus.length > 0 && (
          <section
            aria-label="Test corpus"
            className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-[3px] border border-border bg-night-900 px-3 py-1.5 font-mono text-[0.72rem] text-fog-dim"
          >
            <span className="text-fog">Test corpus (stdcell fixtures):</span>
            <ul role="list" className="flex list-none flex-wrap gap-x-3 gap-y-1 p-0">
              {corpus.map((l) => (
                <li key={l.slug}>
                  <a href={`/${l.slug}/`} className="no-underline hover:underline">
                    {l.name}
                  </a>
                </li>
              ))}
            </ul>
          </section>
        )}
      </section>

      {/* 12-Stage Agent Tapeout X-Ray Bench */}
      <section id="xray" aria-labelledby="xray-heading" className="mt-6 scroll-mt-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2
            id="xray-heading"
            className="font-mono text-[0.95rem] font-semibold tracking-wider text-orange uppercase"
          >
            12-Stage Agent Tapeout X-Ray
          </h2>
          <span className="font-mono text-[0.73rem] text-fog-dim">
            Hash-pinned loop from{" "}
            <a
              href={`${REPO}/tree/main/examples/design-pipeline`}
              className="text-cyan no-underline hover:underline"
            >
              examples/design-pipeline/
            </a>{" "}
            · spec &rarr; gm/Id &rarr; schematic &rarr; 06-layout.gds &rarr; DRC/LVS &rarr;
            3D MoM &rarr; WASM ngspice-45.2
          </span>
        </div>
        <TapeoutXrayBench layouts={layouts} />
      </section>

      {/* Compact 1-row collapsible CLI, MCP & CI Quick-Start Drawer */}
      <section
        id="quick-start"
        aria-labelledby="quick-start-heading"
        className="mt-5 mb-2 scroll-mt-4"
      >
        <details className="rounded-[3px] border border-border bg-panel">
          <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 font-mono text-[0.78rem] hover:text-cyan">
            <span
              id="quick-start-heading"
              className="font-semibold tracking-wider text-orange uppercase"
            >
              CLI, MCP Server &amp; CI Quick Start
            </span>
            <span className="flex flex-wrap items-center gap-2 text-[0.72rem] text-fog-dim">
              <span>
                Open-PDK decks:{" "}
                {decks.map((d, i) => (
                  <span key={d}>
                    {i > 0 && " · "}
                    <code className="text-cyan">{d}</code>
                  </span>
                ))}
              </span>
              <span>·</span>
              <span>
                {verb_count} headless verbs · {mcp_tool_count} MCP tools
              </span>
            </span>
          </summary>

          <div className="grid grid-cols-1 gap-3 border-t border-border bg-night p-3.5 lg:grid-cols-3">
            <div className="rounded-[3px] border border-border bg-panel p-3">
              <div className="mb-1.5 flex items-center justify-between font-mono text-[0.72rem]">
                <span className="font-semibold text-orange">1. HEADLESS CLI SESSION</span>
                <a
                  href={`${REPO}/tree/main/docs/cli`}
                  className="text-cyan no-underline hover:underline"
                >
                  CLI docs ↗
                </a>
              </div>
              <pre
                aria-label="first session"
                className="overflow-x-auto rounded-[3px] border border-border bg-night p-2.5 font-mono text-[0.72rem] leading-[1.55] text-fog"
              >
                {`curl -O ${SAMPLE_URL}
klt layers ${SAMPLE}.gds
klt stats ${SAMPLE}.gds --per-layer
klt drc ${SAMPLE}.gds --deck sky130 --format json
klt render ${SAMPLE}.gds -o renders`}
              </pre>
            </div>

            <div className="rounded-[3px] border border-border bg-panel p-3">
              <div className="mb-1.5 flex items-center justify-between font-mono text-[0.72rem]">
                <span className="font-semibold text-orange">
                  2. AGENT MCP ({mcp_tool_count} TOOLS)
                </span>
                <a
                  href={`${REPO}/blob/main/docs/guides/mcp-server.md`}
                  className="text-cyan no-underline hover:underline"
                >
                  MCP guide ↗
                </a>
              </div>
              <pre
                aria-label="MCP server"
                className="overflow-x-auto rounded-[3px] border border-border bg-night p-2.5 font-mono text-[0.72rem] leading-[1.55] text-fog"
              >
                {`pip install 'klayout-tools[mcp]'
{
  "mcpServers": {
    "klayout-tools": {
      "command": "klt",
      "args": ["mcp", "serve", "--workspace-root", "."]
    }
  }
}`}
              </pre>
            </div>

            <div className="rounded-[3px] border border-border bg-panel p-3">
              <div className="mb-1.5 flex items-center justify-between font-mono text-[0.72rem]">
                <span className="font-semibold text-orange">3. GITHUB ACTION &amp; CONTRACT</span>
                <a
                  href={`${REPO}/blob/main/docs/json-contract.md`}
                  className="text-cyan no-underline hover:underline"
                >
                  JSON contract ↗
                </a>
              </div>
              <pre
                aria-label="GitHub Action"
                className="overflow-x-auto rounded-[3px] border border-border bg-night p-2.5 font-mono text-[0.72rem] leading-[1.55] text-fog"
              >
                {`- uses: 2AMLogic/klayout-tools@v${release.version}
  with:
    layout: layout/my_block.gds
    verbs: drc,layout-metrics
    deck: sky130`}
              </pre>
            </div>
          </div>
        </details>
      </section>
    </main>
  );
}
