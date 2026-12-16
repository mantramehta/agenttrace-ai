// Generate (or check) the TypeScript types of the read-only API from its real OpenAPI schema.
//
//   npm run api:generate   rewrites openapi.json and src/api/schema.d.ts
//   npm run api:check      fails when either committed file differs from what the current
//                          Python API produces (the contract-drift guard)
//
// The schema comes from the FastAPI app object itself (scripts/dump_openapi.py): no server and
// no database are needed. Nothing here reads .env or any secret.
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import openapiTS, { astToString } from "openapi-typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const specPath = resolve(root, "openapi.json");
const typesPath = resolve(root, "src/api/schema.d.ts");
const check = process.argv.includes("--check");
const lf = (text) => text.replace(/\r\n/g, "\n");

const spec = lf(
  execFileSync("uv", ["run", "python", "scripts/dump_openapi.py"], {
    cwd: root,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "inherit"],
  }),
);
const types = lf(astToString(await openapiTS(JSON.parse(spec))));

if (!check) {
  writeFileSync(specPath, spec);
  writeFileSync(typesPath, types);
  console.log("wrote openapi.json and src/api/schema.d.ts");
} else {
  const stale = [
    ["openapi.json", spec, specPath],
    ["src/api/schema.d.ts", types, typesPath],
  ].filter(([, fresh, path]) => lf(readFileSync(path, "utf8")) !== fresh);
  if (stale.length > 0) {
    console.error(
      `API contract drift: ${stale.map(([name]) => name).join(", ")} out of date. Run: npm run api:generate`,
    );
    process.exit(1);
  }
  console.log("API contract up to date");
}
