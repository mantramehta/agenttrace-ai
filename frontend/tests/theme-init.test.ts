// @vitest-environment node
//
// public/theme-init.js runs before the first paint. It is a classic script, so it is tested here by
// running its text against stub `window` and `document` objects, and by checking it against the app.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(resolve(import.meta.dirname, path), "utf8");
const script = read("../public/theme-init.js");

function run(localStorage: unknown): string | null {
  let attribute: string | null = null;
  const document = { documentElement: { setAttribute: (_name: string, value: string) => (attribute = value) } };
  new Function("window", "document", script)({ localStorage }, document);
  return attribute;
}
const storing = (value: string | null) => ({ getItem: () => value });

describe("theme-init.js", () => {
  it("uses the same storage key and attribute as the app", () => {
    const app = read("../src/theme.ts");
    const key = /export const STORAGE_KEY = "([^"]+)"/.exec(app)?.[1];
    expect(key).toBe("agenttrace.theme");
    expect(script).toContain(`getItem("${key}")`);
    expect(script).toContain('setAttribute("data-theme"');
    expect(app).toContain('setAttribute("data-theme"');
    expect(read("../src/index.css")).toContain('[data-theme="dark"]');
  });

  it.each(["light", "dark"])("applies a stored %s preference", (stored) => {
    expect(run(storing(stored))).toBe(stored);
  });

  it.each([null, "system", "", "purple", "DARK", "<script>"])("leaves System alone for %j", (stored) => {
    expect(run(storing(stored))).toBeNull();
  });

  it("survives blocked storage, whether reading it or merely touching it", () => {
    expect(
      run({
        getItem: () => {
          throw new Error("blocked");
        },
      }),
    ).toBeNull();
    const document = { documentElement: { setAttribute: () => undefined } };
    const blocked = {
      get localStorage(): never {
        throw new Error("blocked");
      },
    };
    expect(() => new Function("window", "document", script)(blocked, document)).not.toThrow();
  });

  it("is loaded as a same-origin script before the app, with no inline code", () => {
    const html = read("../index.html");
    const init = html.indexOf('<script src="/theme-init.js"></script>');
    expect(init).toBeGreaterThan(-1);
    expect(init).toBeLessThan(html.indexOf('type="module"'));
    expect(html.match(/<script(?![^>]*\bsrc=)[^>]*>/g)).toBeNull(); // every script has a src
  });
});
