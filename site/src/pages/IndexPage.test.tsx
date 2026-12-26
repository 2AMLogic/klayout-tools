// @vitest-environment jsdom
/**
 * Landing-page content tests: release badge, verb/MCP counts and deck names
 * come from the generated `cliData`, `#capabilities` and `#docs` dumps are
 * omitted in favor of the compact CLI/MCP drawer, and the quick start's sample
 * GDS is one this site actually serves.
 */
import { existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { IndexPage } from "./IndexPage";
import { cliData } from "@/data/cliData";

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function renderPage() {
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
  return render(<IndexPage layouts={[]} />);
}

describe("IndexPage", () => {
  it("shows the latest release from the generated CLI data", () => {
    renderPage();
    expect(screen.getByTestId("release-badge")).toHaveTextContent(
      `v${cliData.release.version} on PyPI`,
    );
  });

  it("reports generated verb and MCP counts without dumping #capabilities or #docs", () => {
    const { container } = renderPage();
    expect(screen.getAllByText(new RegExp(`${cliData.verb_count} verbs`)).length).toBeGreaterThan(
      0,
    );
    expect(screen.getAllByText(new RegExp(`${cliData.mcp_tool_count} MCP`)).length).toBeGreaterThan(
      0,
    );
    expect(container.querySelector("#capabilities")).toBeNull();
    expect(container.querySelector("#docs")).toBeNull();
    expect(container.querySelector("#gallery")).not.toBeNull();
    expect(container.querySelector("#xray")).not.toBeNull();
  });

  it("names every built-in deck", () => {
    renderPage();
    for (const deck of cliData.decks) {
      expect(screen.getAllByText(deck).length).toBeGreaterThan(0);
    }
  });

  it("no longer presents the CLI as unbuilt scaffolding or contains em-dashes", () => {
    const { container } = renderPage();
    expect(screen.queryByText(/scaffold/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/building toward/i)).not.toBeInTheDocument();
    expect(container.textContent).not.toContain("\u2014");
  });

  it("points the quick start at a GDS the gallery build publishes", () => {
    renderPage();
    const pre = screen.getByLabelText("first session");
    const match = pre.textContent?.match(/klayout-tools\.org\/blocks\/([^/]+)\/([^\s]+\.gds)/);
    expect(match).not.toBeNull();
    const [, slug, file] = match!;
    expect(existsSync(resolve(REPO_ROOT, "blocks", slug, "output", file))).toBe(true);
  });
});
