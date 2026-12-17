// @vitest-environment node
//
// The Overview is styled only with the design system's colour tokens, so it follows Light, Dark and System
// automatically. Every colour utility it uses must name a token defined for the theme (index.css), and each
// of those tokens is held to WCAG AA in BOTH themes by tests/contrast.test.ts.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(resolve(import.meta.dirname, path), "utf8");
const css = read("../src/index.css");
const defined = new Set([...css.matchAll(/--color-([a-z-]+):/g)].map((m) => m[1]!));
const NON_COLOUR = new Set(["xs", "sm", "base", "lg", "xl", "2xl", "3xl", "4xl", "left", "right", "center", "wrap", "nowrap", "balance", "pretty"]);

describe("the Overview's colours", () => {
  it.each(["../src/pages/OverviewPage.tsx"])("%s uses only defined theme tokens", (file) => {
    const source = read(file);
    const used = new Set(
      [...source.matchAll(/\b(?:hover:|focus:|group-hover:)?(?:bg|text|border|divide|outline|ring|fill|stroke)-([a-z][a-z-]*[a-z])\b/g)]
        .map((m) => m[1]!)
        .filter((name) => !NON_COLOUR.has(name)),
    );
    const colours = [...used].filter((name) => /^(canvas|surface|sunken|line|line-strong|ink|muted|accent|accent-ink|accent-soft|pass|pass-bg|fail|fail-bg|inconclusive|inconclusive-bg|error|error-bg)$/.test(name));
    expect(colours.length).toBeGreaterThan(3); // the page does use the palette
    for (const name of colours) expect(defined.has(name), `--color-${name}`).toBe(true);
    // Anything else that looks like a colour utility is a hard-coded colour: not allowed.
    const stray = [...used].filter((n) => /^(white|black|gray|grey|slate|zinc|red|green|blue|yellow|amber|orange|emerald|indigo|neutral|stone|sky|rose)/.test(n));
    expect(stray).toEqual([]);
    expect(source).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(/);
  });

  it("introduces no new colour, font or external asset to the stylesheet", () => {
    expect(css).not.toMatch(/https?:\/\//);
    expect(read("../src/pages/OverviewPage.tsx")).not.toMatch(/<img|@import|url\(|font-family/);
  });
});
