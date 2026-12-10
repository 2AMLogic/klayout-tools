import { describe, it, expect, beforeEach, afterEach } from "vitest";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { ensureCliData } from "./ensure-cli-data.mjs";

describe("ensure-cli-data", () => {
  let root;
  let dataPath;
  let scriptPath;

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), "klt-ensure-cli-data-"));
    const dataDir = join(root, "site", "src", "data");
    mkdirSync(dataDir, { recursive: true });
    dataPath = join(dataDir, "cli.generated.json");
    scriptPath = join(root, "scripts", "gen_site_cli_data.py");
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
  });

  it("is a no-op without calling uv when cli.generated.json already exists", () => {
    writeFileSync(dataPath, "{}\n");
    let called = false;
    const result = ensureCliData({
      dataPath,
      repoRoot: root,
      scriptPath,
      spawnFn: () => {
        called = true;
        return { status: 0 };
      },
    });
    expect(result).toEqual({ generated: false, status: 0 });
    expect(called).toBe(false);
  });

  it("invokes uv from the repo root when cli.generated.json is absent", () => {
    const calls = [];
    const result = ensureCliData({
      dataPath,
      repoRoot: root,
      scriptPath,
      spawnFn: (cmd, args, opts) => {
        calls.push({ cmd, args, opts });
        writeFileSync(dataPath, "{}\n");
        return { status: 0 };
      },
    });
    expect(result).toEqual({ generated: true, status: 0 });
    expect(calls).toHaveLength(1);
    expect(calls[0].cmd).toBe("uv");
    expect(calls[0].args).toEqual(["run", "--frozen", "python", scriptPath]);
    expect(calls[0].opts.cwd).toBe(root);
  });

  it("regenerates even when the file already exists if force is true", () => {
    writeFileSync(dataPath, "{}\n");
    let calls = 0;
    const result = ensureCliData({
      dataPath,
      repoRoot: root,
      scriptPath,
      force: true,
      spawnFn: () => {
        calls += 1;
        return { status: 0 };
      },
    });
    expect(result).toEqual({ generated: true, status: 0 });
    expect(calls).toBe(1);
  });

  it("reports an actionable error when uv is missing", () => {
    const errors = [];
    const err = Object.assign(new Error("spawn uv ENOENT"), { code: "ENOENT" });
    const result = ensureCliData({
      dataPath,
      repoRoot: root,
      scriptPath,
      spawnFn: () => ({ error: err, status: null }),
      logError: (msg) => errors.push(msg),
    });
    expect(result).toEqual({ generated: false, status: 1 });
    expect(errors.join("\n")).toContain("uv");
    expect(errors.join("\n")).toContain("gen_site_cli_data.py");
  });

  it("propagates a non-zero generator exit status", () => {
    const errors = [];
    const result = ensureCliData({
      dataPath,
      repoRoot: root,
      scriptPath,
      spawnFn: () => ({ status: 2 }),
      logError: (msg) => errors.push(msg),
    });
    expect(result).toEqual({ generated: false, status: 2 });
    expect(errors.join("\n")).toContain("exited with status 2");
  });
});
