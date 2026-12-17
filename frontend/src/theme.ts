import { useCallback, useEffect, useState, useSyncExternalStore } from "react";

/**
 * Theme preference: Light, Dark or System.
 *
 * - The preference is stored in localStorage under STORAGE_KEY as "light", "dark" or "system".
 * - It is applied as an optional `data-theme` attribute on <html>: "light" / "dark" force a theme,
 *   and no attribute means System, where the stylesheet's `prefers-color-scheme` media query decides.
 *   So following the operating system, including live changes, needs no JavaScript at all.
 * - `public/theme-init.js` applies a stored Light or Dark before the first paint (no flash). It must
 *   keep the same key and values; src/theme.test.ts checks that.
 * - Storage can be unavailable or hold junk: the app then behaves as System and never throws.
 */
export type ThemePreference = "light" | "dark" | "system";
export type ResolvedTheme = "light" | "dark";

export const STORAGE_KEY = "agenttrace.theme";
export const PREFERENCES: readonly ThemePreference[] = ["light", "dark", "system"];
const DARK_QUERY = "(prefers-color-scheme: dark)";

export function parsePreference(value: unknown): ThemePreference {
  return value === "light" || value === "dark" ? value : "system";
}

export function readPreference(storage: Pick<Storage, "getItem"> | null = safeStorage()): ThemePreference {
  try {
    return parsePreference(storage?.getItem(STORAGE_KEY));
  } catch {
    return "system";
  }
}

export function writePreference(preference: ThemePreference, storage: Pick<Storage, "setItem" | "removeItem"> | null = safeStorage()): void {
  try {
    if (preference === "system") storage?.removeItem(STORAGE_KEY);
    else storage?.setItem(STORAGE_KEY, preference);
  } catch {
    // Private mode or a full quota: the choice still applies for this page view.
  }
}

/** Light and Dark force the theme; System removes the attribute so the OS preference decides. */
export function applyPreference(preference: ThemePreference, root: HTMLElement = document.documentElement): void {
  if (preference === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", preference);
}

/** What the page actually shows: the explicit choice, or the OS preference for System. */
export function resolveTheme(preference: ThemePreference, systemPrefersDark: boolean): ResolvedTheme {
  if (preference === "system") return systemPrefersDark ? "dark" : "light";
  return preference;
}

function safeStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null; // access itself can throw (blocked storage)
  }
}

function darkQuery(): MediaQueryList | null {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia(DARK_QUERY) : null;
}

function subscribeSystem(onChange: () => void): () => void {
  const query = darkQuery();
  query?.addEventListener("change", onChange);
  return () => query?.removeEventListener("change", onChange);
}

/** The OS colour preference, live. */
export function useSystemPrefersDark(): boolean {
  return useSyncExternalStore(subscribeSystem, () => darkQuery()?.matches ?? false, () => false);
}

export function useTheme(): { preference: ThemePreference; resolved: ResolvedTheme; setPreference: (next: ThemePreference) => void } {
  const [preference, setPreferenceState] = useState<ThemePreference>(() => readPreference());
  const systemDark = useSystemPrefersDark();

  // Keep the document in step with the preference (a no-op when theme-init.js already applied it).
  useEffect(() => applyPreference(preference), [preference]);

  // Another tab changed the preference.
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === STORAGE_KEY || event.key === null) setPreferenceState(readPreference());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const setPreference = useCallback((next: ThemePreference) => {
    writePreference(next);
    setPreferenceState(next);
  }, []);

  return { preference, resolved: resolveTheme(preference, systemDark), setPreference };
}
