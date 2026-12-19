/**
 * Ensure `site/src/data/cli.generated.json` exists before local Vite/TypeScript/
 * Vitest entry points run (issue #5005).
 *
 * `cli.generated.json` is generated from the `klt` CLI registry by
 * `scripts/gen_site_cli_data.py` and is gitignored so automatic releases touch
 * only `pyproject.toml` and `CHANGELOG.md`. Without this step, a fresh checkout
 * fails `npm run check`, `npm test`, `npm run dev` and `npm run build` with
 * TS2307 (`Cannot find module './cli.generated.json'`).
 *
 * Behaviour:
 *   - Default (no flags): no-op when `cli.generated.json` is already on disk,
 *     so `scripts/deploy-site.sh --no-regen-data` (Node-only build with a
 *     pre-generated file) never invokes `uv`, and CI / `deploy-site.sh` (which
 *     already ran the generator explicitly) do not regenerate twice.
 *   - `--force`: always re-run `uv run --frozen python scripts/gen_site_cli_data.py`
 *     from the repository root to refresh the file after CLI or CHANGELOG edits.
 */

import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
export const SITE_DIR = resolve(SCRIPT_DIR, "..");
export const REPO_ROOT = resolve(SITE_DIR, "..");
export const DEFAULT_DATA_PATH = join(SITE_DIR, "src", "data", "cli.generated.json");
export const DEFAULT_GEN_SCRIPT = join(REPO_ROOT, "scripts", "gen_site_cli_data.py");

/**
 * Generate `cli.generated.json` via `uv` when missing (or when `force` is true).
 *
 * @param {object} [options]
 * @param {string} [options.dataPath]
 * @param {string} [options.repoRoot]
 * @param {string} [options.scriptPath]
 * @param {boolean} [options.force]
 * @param {string} [options.uvBin]
 * @param {typeof spawnSync} [options.spawnFn]
 * @param {(msg: string) => void} [options.logError]
 * @returns {{ generated: boolean, status: number }}
 */
export function ensureCliData({
  dataPath = DEFAULT_DATA_PATH,
  repoRoot = REPO_ROOT,
  scriptPath = DEFAULT_GEN_SCRIPT,
  force = false,
  uvBin = "uv",
  spawnFn = spawnSync,
  logError = (msg) => console.error(msg),
} = {}) {
  if (!force && existsSync(dataPath)) {
    return { generated: false, status: 0 };
  }

  const result = spawnFn(uvBin, ["run", "--frozen", "python", scriptPath], {
    cwd: repoRoot,
    stdio: "inherit",
  });

  if (result.error) {
    if (result.error.code === "ENOENT") {
      logError(
        `[ensure-cli-data] ERROR: ${dataPath} is missing and '${uvBin}' was not found.\n` +
          `Install uv and run 'uv run --frozen python scripts/gen_site_cli_data.py' from the repository root,\n` +
          `or place a pre-generated cli.generated.json at ${dataPath}.`,
      );
    } else {
      logError(`[ensure-cli-data] ERROR: failed to invoke '${uvBin}': ${result.error.message}`);
    }
    return { generated: false, status: 1 };
  }

  const status = result.status ?? 1;
  if (status !== 0) {
    logError(
      `[ensure-cli-data] ERROR: 'uv run --frozen python scripts/gen_site_cli_data.py' exited with status ${status}.`,
    );
    return { generated: false, status };
  }

  return { generated: true, status: 0 };
}

export function main(argv = process.argv.slice(2)) {
  const unknown = argv.filter((arg) => arg !== "--force");
  if (unknown.length > 0) {
    console.error(`[ensure-cli-data] ERROR: unknown argument(s): ${unknown.join(" ")}`);
    process.exit(2);
  }
  const force = argv.includes("--force");
  const { status } = ensureCliData({ force });
  if (status !== 0) {
    process.exit(status);
  }
}

// Only run when invoked directly (not when imported by tests).
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
