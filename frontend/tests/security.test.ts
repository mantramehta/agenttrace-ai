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
  // The one exception to "no storage": the theme preference (Light / Dark / System), which is not a secret.
  const THEME_MODULE = "src/theme.ts";
  const isThemeModule = (path: string) => relative(root, path).replaceAll("\\", "/") === THEME_MODULE;

  it("reads no environment, storage or cookies, so no secret can reach it", () => {
    for (const path of app) {
      const text = readFileSync(path, "utf8");
      const forbidden = [/import\.meta\.env/, /process\.env/, /sessionStorage/, /document\.cookie/, /VITE_/];
      if (!isThemeModule(path)) forbidden.push(/localStorage/);
      for (const pattern of forbidden) {
        expect(text, `${relative(root, path)} must not use ${pattern}`).not.toMatch(pattern);
      }
    }
  });

  it("limits the one storage use to the theme preference: a single key, values light or dark", () => {
    const text = read(THEME_MODULE);
    expect(text.match(/localStorage/g)).toHaveLength(2); // the doc comment, and the one guarded accessor
    expect(text).toContain('export const STORAGE_KEY = "agenttrace.theme"');
    // every storage call names the theme key, and only a validated preference is ever written
    expect(text.match(/\.(get|set|remove)Item\(/g)).toHaveLength(3);
    expect(text.match(/\.(get|set|remove)Item\(STORAGE_KEY/g)).toHaveLength(3);
    expect(text).toMatch(/setItem\(STORAGE_KEY, preference\)/);
    expect(text).not.toMatch(/getItem\((?!STORAGE_KEY)|setItem\((?!STORAGE_KEY)|key\(|\.length|clear\(|Object\.(keys|entries)\(.*[sS]torage/);
    expect(text).not.toMatch(/fetch\(|XMLHttpRequest|sendBeacon|postMessage/);
  });

  it("injects no raw HTML and evaluates no code", () => {
    for (const path of app) {
      expect(readFileSync(path, "utf8"), relative(root, path)).not.toMatch(/dangerouslySetInnerHTML|innerHTML|outerHTML|\beval\(|new Function\(/);
    }
  });

  // The one exception to "no external host": src/links.ts, which names this project's own GitHub repository for
  // ordinary links a visitor may follow. Nothing in it is fetched or embedded (see the next two tests).
  const LINKS_MODULE = "src/links.ts";
  const isLinksModule = (path: string) => relative(root, path).replaceAll("\\", "/") === LINKS_MODULE;

  it("names no external host: assets and APIs are local (no CDN, no fonts, no analytics)", () => {
    for (const path of [...app, join(root, "index.html")]) {
      if (isLinksModule(path)) continue;
      expect(readFileSync(path, "utf8"), relative(root, path)).not.toMatch(/https?:\/\/(?!127\.0\.0\.1|localhost|www\.w3\.org\/2000\/svg)/);
    }
    // The only classic script is the same-origin theme initializer; everything else is a module.
    const html = read("index.html").replace('<script src="/theme-init.js"></script>', "");
    expect(html).not.toMatch(/<script(?![^>]*type="module")[^>]*>|<link[^>]*href="https?:/);
    expect(read("index.html").match(/<script\b/g)).toHaveLength(2);
  });

  it("keeps the theme initializer tiny, local and inert: it only sets one attribute from one key", () => {
    const script = read("public/theme-init.js");
    const code = script.replace(/\/\/.*$/gm, "");
    expect(code.match(/getItem\(/g)).toHaveLength(1);
    expect(code.match(/setAttribute\(/g)).toHaveLength(1);
    expect(code).not.toMatch(/fetch|XMLHttpRequest|sendBeacon|eval|Function\(|import|document\.(write|cookie)|innerHTML|https?:|setItem|removeItem|location|\.src\b/);
    expect(script.length).toBeLessThan(1000);
  });

  it("limits the external addresses to this project's own GitHub repository, as links only", () => {
    const text = read(LINKS_MODULE);
    const urls = text.match(/https?:\/\/[^\s"'`]+/g) ?? [];
    expect(urls.length).toBeGreaterThan(0);
    for (const url of urls) expect(url, url).toMatch(/^https:\/\/github\.com\/mantramehta\/agenttrace-ai(\/|$)/);
    expect(text).not.toMatch(/\.(js|css|woff2?|png|svg|jpg)(\b|$)|cdn|analytics|fonts\./i); // never an asset or a tracker
    // Where the addresses are used: only as an anchor's href, never fetched, never embedded.
    for (const path of app) {
      const code = readFileSync(path, "utf8");
      if (isLinksModule(path) || !/GATE_EXAMPLE_URL|GATE_DOCS_URL|REPO_URL/.test(code)) continue;
      expect(code, relative(root, path)).not.toMatch(/fetch\(|<(img|script|iframe|link|embed|object|video|audio)\b|src=|new URL\(/);
      expect(code, relative(root, path)).toContain('rel="noopener noreferrer"');
    }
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
