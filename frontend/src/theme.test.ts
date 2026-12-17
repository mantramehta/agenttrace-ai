import { afterEach, describe, expect, it } from "vitest";
import { STORAGE_KEY, applyPreference, parsePreference, readPreference, resolveTheme, writePreference } from "./theme";

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

const store = (initial: Record<string, string> = {}) => {
  const data = new Map(Object.entries(initial));
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
    data,
  };
};
const throwing = {
  getItem: () => {
    throw new Error("blocked");
  },
  setItem: () => {
    throw new Error("blocked");
  },
  removeItem: () => {
    throw new Error("blocked");
  },
};

describe("preference parsing and storage", () => {
  it("accepts only light and dark; everything else is System", () => {
    expect(parsePreference("light")).toBe("light");
    expect(parsePreference("dark")).toBe("dark");
    for (const junk of ["system", "", "DARK", "auto", null, undefined, 1, {}]) expect(parsePreference(junk)).toBe("system");
  });

  it("round-trips Light and Dark, and stores nothing for System", () => {
    const s = store();
    writePreference("dark", s);
    expect(readPreference(s)).toBe("dark");
    writePreference("light", s);
    expect(s.data.get(STORAGE_KEY)).toBe("light");
    writePreference("system", s);
    expect(s.data.has(STORAGE_KEY)).toBe(false);
    expect(readPreference(s)).toBe("system");
  });

  it("falls back to System, and never throws, when storage is blocked or holds junk", () => {
    expect(readPreference(throwing)).toBe("system");
    expect(() => writePreference("dark", throwing)).not.toThrow();
    expect(readPreference(null)).toBe("system");
    expect(readPreference(store({ [STORAGE_KEY]: "<script>" }))).toBe("system");
  });
});

describe("applying and resolving", () => {
  it("forces Light and Dark with the attribute, and System removes it", () => {
    applyPreference("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    applyPreference("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    applyPreference("system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it.each([
    ["light", false, "light"],
    ["light", true, "light"], // a manual Light beats a dark OS
    ["dark", false, "dark"], // a manual Dark beats a light OS
    ["dark", true, "dark"],
    ["system", false, "light"],
    ["system", true, "dark"],
  ] as const)("precedence: %s with system dark=%s shows %s", (preference, systemDark, expected) => {
    expect(resolveTheme(preference, systemDark)).toBe(expected);
  });
});
