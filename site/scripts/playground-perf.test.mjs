import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const SITE_DIR = join(dirname(fileURLToPath(import.meta.url)), "..");

// The harness imports the ~19 MB WASM engine at module top level; a fake
// stands in for it, as in src/lib/playground/engine.test.ts.
vi.mock("eecircuit-engine", () => ({
  Simulation: class {
    async start() {}
    setNetList() {}
    async runSim() {
      return {
        header: "Title: * fake\nCommand: ngspice-45.2, Build fake\n",
        numPoints: 3,
        variableNames: ["time", "out"],
      };
    }
  },
}));

import { enginePin, main } from "./playground-perf.mjs";

function writeManifest(root, spec) {
  const pkg = { dependencies: {} };
  if (spec !== undefined) pkg.dependencies["eecircuit-engine"] = spec;
  writeFileSync(join(root, "package.json"), JSON.stringify(pkg));
}

function pinnedVersion() {
  return JSON.parse(readFileSync(join(SITE_DIR, "package.json"), "utf8")).dependencies[
    "eecircuit-engine"
  ];
}

describe("enginePin", () => {
  let root;

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), "klt-playground-perf-"));
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
  });

  it("reads the eecircuit-engine pin from package.json", () => {
    writeManifest(root, "9.9.9");
    expect(enginePin(root)).toBe("9.9.9");
  });

  it("reports a range pin verbatim instead of resolving it", () => {
    writeManifest(root, "^1.9.0");
    expect(enginePin(root)).toBe("^1.9.0");
  });

  it("throws when eecircuit-engine is not pinned", () => {
    writeManifest(root, undefined);
    expect(() => enginePin(root)).toThrow(/eecircuit-engine/);
  });
});

describe("playground-perf report", () => {
  it("reports the package.json pin as engine_version", async () => {
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    try {
      await main(true);
      const report = JSON.parse(log.mock.calls[0][0]);
      expect(report.engine_version).toBe(pinnedVersion());
      expect(Object.keys(report)).toEqual([
        "deck",
        "engine_version",
        "ngspice",
        "start_ms",
        "first_run_ms",
        "second_run_ms",
        "num_points",
        "variables",
      ]);
    } finally {
      log.mockRestore();
    }
  });
});
