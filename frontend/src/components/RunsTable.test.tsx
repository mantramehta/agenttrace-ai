import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it } from "vitest";
import { makeRun } from "../test/fixtures";
import { RunsTable } from "./RunsTable";

afterEach(() => cleanup());

describe("RunsTable", () => {
  it("scrolls sideways inside its own wrapper, which is the containing block of the table's sr-only text", () => {
    render(
      <MemoryRouter>
        <RunsTable runs={[makeRun()]} sort="-started_at" onSort={() => undefined} />
      </MemoryRouter>,
    );
    const wrapper = screen.getByRole("table").parentElement!;
    // Regression (M6.1): without `relative`, the absolutely positioned sr-only spans in the right-hand cells
    // escaped the wrapper's clipping and made the whole page pan sideways on narrow screens and at 1024 px.
    expect(wrapper.className).toContain("overflow-x-auto");
    expect(wrapper.className).toMatch(/(^|\s)relative(\s|$)/);
    expect(wrapper.querySelectorAll(".sr-only").length).toBeGreaterThan(0); // the text that needs containing
    for (const el of wrapper.querySelectorAll(".sr-only")) {
      let node: Element | null = el.parentElement;
      while (node && node !== wrapper) node = node.parentElement;
      expect(node, "every sr-only element sits inside the wrapper").toBe(wrapper);
    }
  });
});
