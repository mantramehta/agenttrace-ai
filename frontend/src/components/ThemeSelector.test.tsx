import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { STORAGE_KEY } from "../theme";
import { ThemeSelector } from "./ThemeSelector";

/** A controllable `prefers-color-scheme: dark` media query. */
function fakeSystem(initialDark: boolean) {
  let dark = initialDark;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (query: string) => ({
    media: query,
    get matches() {
      return dark;
    },
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  }));
  return {
    set(next: boolean) {
      dark = next;
      act(() => listeners.forEach((fn) => fn()));
    },
    listeners,
  };
}

const root = document.documentElement;
const radio = (name: string) => screen.getByRole("radio", { name }) as HTMLInputElement;
const status = () => screen.getByText(/Following your system|Showing/).textContent;

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  root.removeAttribute("data-theme");
});

describe("ThemeSelector", () => {
  it("is an accessible radio group named Theme, with Light, Dark and System", () => {
    fakeSystem(false);
    render(<ThemeSelector />);
    const group = screen.getByRole("group", { name: "Theme" });
    expect(group.tagName).toBe("FIELDSET");
    expect(screen.getAllByRole("radio").map((r) => (r as HTMLInputElement).value)).toEqual(["light", "dark", "system"]);
    for (const input of screen.getAllByRole("radio")) {
      expect((input as HTMLInputElement).name).toBe("theme"); // one native group: arrow keys move and select
      expect(input.getAttribute("tabindex")).toBeNull(); // reachable with Tab, never removed from the order
    }
    expect(screen.getByText("Light").closest("label")!.className).toContain("has-focus-visible:outline-accent"); // visible focus
  });

  it("starts on System with no stored preference and no forced theme", () => {
    fakeSystem(false);
    render(<ThemeSelector />);
    expect(radio("System").checked).toBe(true);
    expect(root.hasAttribute("data-theme")).toBe(false);
    expect(status()).toBe("Following your system: light");
  });

  it("applies and persists Dark, then Light, then System", () => {
    fakeSystem(false);
    render(<ThemeSelector />);
    fireEvent.click(radio("Dark"));
    expect(root.getAttribute("data-theme")).toBe("dark");
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe("dark");
    fireEvent.click(radio("Light"));
    expect(root.getAttribute("data-theme")).toBe("light");
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe("light");
    fireEvent.click(radio("System"));
    expect(root.hasAttribute("data-theme")).toBe(false);
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it("restores the stored preference after a reload, and applies it", () => {
    fakeSystem(false);
    window.localStorage.setItem(STORAGE_KEY, "dark");
    render(<ThemeSelector />);
    expect(radio("Dark").checked).toBe(true);
    expect(root.getAttribute("data-theme")).toBe("dark");
    cleanup(); // a reload: the whole app mounts again
    root.removeAttribute("data-theme");
    render(<ThemeSelector />);
    expect(radio("Dark").checked).toBe(true);
    expect(root.getAttribute("data-theme")).toBe("dark");
  });

  it("treats a junk stored value as System", () => {
    fakeSystem(true);
    window.localStorage.setItem(STORAGE_KEY, "neon");
    render(<ThemeSelector />);
    expect(radio("System").checked).toBe(true);
    expect(root.hasAttribute("data-theme")).toBe(false);
  });

  it("follows live operating-system changes while System is selected", () => {
    const system = fakeSystem(false);
    render(<ThemeSelector />);
    expect(status()).toBe("Following your system: light");
    system.set(true);
    expect(status()).toBe("Following your system: dark");
    system.set(false);
    expect(status()).toBe("Following your system: light");
  });

  it("lets a manual Light or Dark override the system, including later system changes", () => {
    const system = fakeSystem(true);
    render(<ThemeSelector />);
    fireEvent.click(radio("Light"));
    expect(status()).toBe("Showing light, whatever your system prefers");
    expect(root.getAttribute("data-theme")).toBe("light");
    system.set(false);
    system.set(true);
    expect(root.getAttribute("data-theme")).toBe("light"); // the OS did not change the forced theme
    fireEvent.click(radio("Dark"));
    system.set(false);
    expect(status()).toBe("Showing dark, whatever your system prefers");
    fireEvent.click(radio("System"));
    expect(status()).toBe("Following your system: light"); // back to following the OS
  });

  it("follows a preference changed in another tab", () => {
    fakeSystem(false);
    render(<ThemeSelector />);
    window.localStorage.setItem(STORAGE_KEY, "dark");
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    });
    expect(radio("Dark").checked).toBe(true);
    expect(root.getAttribute("data-theme")).toBe("dark");
  });

  it("stops listening to the system when it unmounts", () => {
    const system = fakeSystem(false);
    const { unmount } = render(<ThemeSelector />);
    expect(system.listeners.size).toBeGreaterThan(0);
    unmount();
    expect(system.listeners.size).toBe(0);
  });

  it("still works where matchMedia or storage are missing", () => {
    vi.stubGlobal("matchMedia", undefined);
    render(<ThemeSelector />);
    fireEvent.click(radio("Dark"));
    expect(root.getAttribute("data-theme")).toBe("dark");
    expect(status()).toBe("Showing dark, whatever your system prefers");
  });
});
