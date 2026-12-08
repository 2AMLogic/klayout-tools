import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { injectPage } from "./html-template.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const INDEX_TEMPLATE = readFileSync(resolve(HERE, "..", "index.html"), "utf8");

describe("injectPage OpenGraph & Twitter metadata", () => {
  it("preserves 1200x630 og.png social card and 2am.webp favicon on the index route", () => {
    const html = injectPage(INDEX_TEMPLATE, {
      appHtml: "<main>home</main>",
      title: "klayout-tools — IC layout for AI agents",
      description: "Headless IC layout tools.",
      canonicalUrl: "https://klayout-tools.org/",
      ogImage: "https://klayout-tools.org/og.png",
      data: { page: "index" },
    });

    expect(html).toContain('<link rel="icon" type="image/webp" href="/2am.webp" />');
    expect(html).toContain('<link rel="canonical" href="https://klayout-tools.org/" />');
    expect(html).toContain(
      '<meta property="og:image" content="https://klayout-tools.org/og.png" />',
    );
    expect(html).toContain('<meta property="og:image:width" content="1200" />');
    expect(html).toContain('<meta property="og:image:height" content="630" />');
    expect(html).toContain('<meta name="twitter:card" content="summary_large_image" />');
  });

  it("rewrites og:image and twitter:image to /blocks/<slug>/renders/overview.png on block detail pages", () => {
    const html = injectPage(INDEX_TEMPLATE, {
      appHtml: "<main>detail</main>",
      title: "Asap7 Riscv Core — klayout-tools",
      description: "RV32IMC core on ASAP7 7 nm.",
      canonicalUrl: "https://klayout-tools.org/asap7-riscv-core/",
      ogImage: "https://klayout-tools.org/blocks/asap7-riscv-core/renders/overview.png",
      data: { page: "detail" },
    });

    expect(html).toContain("<title>Asap7 Riscv Core — klayout-tools</title>");
    expect(html).toContain(
      '<link rel="canonical" href="https://klayout-tools.org/asap7-riscv-core/" />',
    );
    expect(html).toContain(
      '<meta property="og:url" content="https://klayout-tools.org/asap7-riscv-core/" />',
    );
    expect(html).toContain(
      '<meta property="og:image" content="https://klayout-tools.org/blocks/asap7-riscv-core/renders/overview.png" />',
    );
    expect(html).toContain(
      '<meta name="twitter:image" content="https://klayout-tools.org/blocks/asap7-riscv-core/renders/overview.png" />',
    );
    // Custom die render should drop the hardcoded 1200x630 dimensions.
    expect(html).not.toContain('property="og:image:width"');
    expect(html).not.toContain('property="og:image:height"');
  });
});
