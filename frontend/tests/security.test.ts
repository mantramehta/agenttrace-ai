// @vitest-environment node
//
// Guards for the frontend's security posture. The backend has no authentication, so the app must
// stay local, anonymous, free of secrets and free of external assets.
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import config from "../vite.config.ts";

const root = resolve(import.meta.dirname, "..");
const read = (path: string) => readFileSync(join(root, path), "utf8");

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    return /\.(ts|tsx|css)$/.test(name) ? [path] : [];
  });
}

// Application code: not the generated schema (its comments hold documentation text) and not tests.
const app = sourceFiles(join(root, "src")).filter(
  (path) => !path.endsWith("schema.d.ts") && !/\.test\.tsx?$/.test(path) && !path.includes(`${"src"}\\test`) && !path.includes("src/test"),
);

describe("dev server and proxy", () => {
  const server = config.server;
  it("listens on loopback only, on a fixed port", () => {
    expect(server?.host).toBe("127.0.0.1");
    expect(server?.strictPort).toBe(true);
    expect(config.preview?.host).toBe("127.0.0.1");
  });

  it("forwards /api to a loopback API with the prefix removed, and enables no CORS", () => {
    const proxy = server?.proxy as Record<string, { target: string; rewrite: (path: string) => string }>;
    expect(Object.keys(proxy)).toEqual(["/api"]);
    expect(new URL(proxy["/api"]!.target).hostname).toMatch(/^(127\.0\.0\.1|localhost|\[::1\])$/);
    expect(proxy["/api"]!.rewrite("/api/runs?limit=1")).toBe("/runs?limit=1");
    expect(server?.cors).toBeUndefined();
    expect(JSON.stringify(config)).not.toMatch(/cors/i);
  });

  it("never loads .env files into the build", () => {
    expect(config.envDir).toBe(false);
  });

  it("sends hardening headers", () => {
    expect(server?.headers).toMatchObject({ "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY" });
  });

  it("ships no source maps", () => {
    expect(config.build?.sourcemap).toBe(false);
  });
});

describe("application code", () => {
  it("reads no environment, storage or cookies, so no secret can reach it", () => {
    for (const path of app) {
      const text = readFileSync(path, "utf8");
      for (const forbidden of [/import\.meta\.env/, /process\.env/, /localStorage/, /sessionStorage/, /document\.cookie/, /VITE_/]) {
        expect(text, `${relative(root, path)} must not use ${forbidden}`).not.toMatch(forbidden);
      }
    }
  });

  it("injects no raw HTML and evaluates no code", () => {
    for (const path of app) {
      expect(readFileSync(path, "utf8"), relative(root, path)).not.toMatch(/dangerouslySetInnerHTML|innerHTML|outerHTML|\beval\(|new Function\(/);
    }
  });

  it("names no external host: assets and APIs are local (no CDN, no fonts, no analytics)", () => {
    for (const path of [...app, join(root, "index.html")]) {
      expect(readFileSync(path, "utf8"), relative(root, path)).not.toMatch(/https?:\/\/(?!127\.0\.0\.1|localhost|www\.w3\.org\/2000\/svg)/);
    }
    expect(read("index.html")).not.toMatch(/<script(?![^>]*type="module")[^>]*>|<link[^>]*href="https?:/);
  });

  it("calls fetch in exactly one module, the typed client", () => {
    const callers = app.filter((path) => /\bfetch\(/.test(readFileSync(path, "utf8"))).map((p) => relative(root, p).replaceAll("\\", "/"));
    expect(callers).toEqual(["src/api/client.ts"]);
  });

  it("only ever issues GET requests", () => {
    expect(read("src/api/client.ts")).not.toMatch(/method:\s*"(POST|PUT|PATCH|DELETE)"/);
  });
});

describe("project hygiene", () => {
  it("keeps the runtime dependency list minimal", () => {
    const pkg = JSON.parse(read("package.json")) as { dependencies: Record<string, string>; private: boolean };
    expect(Object.keys(pkg.dependencies).sort()).toEqual(["react", "react-dom", "react-router"]);
    expect(pkg.private).toBe(true); // never published
  });

  it("keeps .env files, dependencies and build output out of git", () => {
    const ignore = readFileSync(resolve(root, "..", ".gitignore"), "utf8").split(/\r?\n/);
    for (const entry of [".env", ".env.*", "node_modules/", "frontend/dist/"]) expect(ignore).toContain(entry);
  });
});
