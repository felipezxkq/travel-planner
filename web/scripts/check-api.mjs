// Drift check: regenerate the API types into a temporary file and fail when the committed
// `src/api/schema.d.ts` differs, i.e. when the backend contract changed without `npm run gen:api`.
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const source = resolve(root, "../services/core/openapi.json");
const committed = join(root, "src/api/schema.d.ts");
const workdir = mkdtempSync(join(tmpdir(), "travel-web-api-"));
const fresh = join(workdir, "schema.d.ts");

try {
  const cli = join(root, "node_modules/openapi-typescript/bin/cli.js");
  const run = spawnSync(process.execPath, [cli, source, "-o", fresh], { cwd: root, encoding: "utf8" });
  if (run.status !== 0) {
    console.error(run.stdout, run.stderr);
    console.error("check:api failed: could not generate types from", source);
    process.exit(2);
  }
  let current;
  try {
    current = readFileSync(committed, "utf8");
  } catch {
    console.error(`check:api failed: ${committed} is missing. Run \`npm run gen:api\`.`);
    process.exit(1);
  }
  if (current !== readFileSync(fresh, "utf8")) {
    console.error(
      "check:api failed: src/api/schema.d.ts is out of date with services/core/openapi.json.\n" +
        "Run `npm run gen:api` and commit the result.",
    );
    process.exit(1);
  }
  console.log("check:api ok: src/api/schema.d.ts matches services/core/openapi.json");
} finally {
  rmSync(workdir, { recursive: true, force: true });
}
