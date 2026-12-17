// @vitest-environment node
//
// The design's colour tokens, read from the real stylesheet, must meet WCAG AA in BOTH themes:
// 4.5:1 for text pairs and 3:1 for the focus ring. If someone retunes a colour and it stops being
// readable, this fails.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(resolve(import.meta.dirname, "../src/index.css"), "utf8");

function tokens(block: string): Record<string, string> {
  return Object.fromEntries([...block.matchAll(/--([a-z-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)].map((m) => [m[1]!, m[2]!]));
}

const rootBlock = /:root\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
// System: the media query (when the page has not forced Light); Dark: the forced attribute block.
const darkBlock = /prefers-color-scheme:\s*dark\)\s*\{\s*:root:not\(\[data-theme="light"\]\)\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
const forcedDarkBlock = /:root\[data-theme="dark"\]\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
const light = tokens(rootBlock);
const dark = { ...light, ...tokens(darkBlock) };

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

const TEXT_PAIRS: [string, string][] = [
  ["ink", "canvas"],
  ["ink", "surface"],
  ["ink", "sunken"],
  ["muted", "canvas"],
  ["muted", "surface"],
  ["muted", "sunken"],
  ["accent", "surface"],
  ["accent", "canvas"],
  ["accent", "accent-soft"],
  ["accent-ink", "accent"],
  ["pass", "pass-bg"],
  ["fail", "fail-bg"],
  ["inconclusive", "inconclusive-bg"],
  ["error", "error-bg"],
  ["pass", "surface"],
  ["fail", "surface"],
  ["inconclusive", "surface"],
  ["error", "surface"],
];

describe.each([
  ["light", light],
  ["dark", dark],
] as const)("%s theme", (_name, theme) => {
  it("defines every token the pairs need", () => {
    for (const [fg, bg] of TEXT_PAIRS) {
      expect(theme[fg], `--${fg}`).toBeDefined();
      expect(theme[bg], `--${bg}`).toBeDefined();
    }
  });

  it.each(TEXT_PAIRS)("%s on %s meets WCAG AA (4.5:1)", (fg, bg) => {
    expect(contrast(theme[fg]!, theme[bg]!)).toBeGreaterThanOrEqual(4.5);
  });

  it("keeps the focus ring visible against the page and the panels (3:1)", () => {
    expect(contrast(theme.accent!, theme.canvas!)).toBeGreaterThanOrEqual(3);
    expect(contrast(theme.accent!, theme.surface!)).toBeGreaterThanOrEqual(3);
  });

  it("keeps the four result states visually distinct hues", () => {
    const states = ["pass", "fail", "inconclusive", "error"].map((n) => theme[n]!);
    expect(new Set(states).size).toBe(4);
  });
});

describe("the stylesheet itself", () => {
  it("parsed both themes", () => {
    expect(Object.keys(light).length).toBeGreaterThan(15);
    expect(darkBlock.length).toBeGreaterThan(0);
  });

  it("writes the dark palette identically for System and for a forced Dark", () => {
    expect(Object.keys(tokens(forcedDarkBlock)).length).toBe(Object.keys(tokens(darkBlock)).length);
    expect(tokens(forcedDarkBlock)).toEqual(tokens(darkBlock));
    expect(forcedDarkBlock).toMatch(/color-scheme:\s*dark/);
  });

  it("never lets a forced Light be overridden by the OS preference", () => {
    expect(css).toMatch(/:root:not\(\[data-theme="light"\]\)/);
    expect(css).not.toMatch(/data-theme="light"\]\s*\{[^}]*--canvas/); // light is simply the :root tokens
  });

  it("makes no network request for assets: fonts are local files", () => {
    expect(css).not.toMatch(/https?:\/\//);
    expect(css).toMatch(/node_modules\/@fontsource-variable\/jetbrains-mono\/files\//);
  });
});
