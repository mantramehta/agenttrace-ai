import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { VerdictChip, resultKind } from "./VerdictChip";

afterEach(() => cleanup());

describe("resultKind", () => {
  it.each([
    ["PASS", "pass"],
    ["passed", "pass"],
    ["FAIL", "fail"],
    ["failed", "fail"],
    ["INCONCLUSIVE", "inconclusive"],
    ["inconclusive", "inconclusive"],
    ["insufficient_evidence", "inconclusive"],
    ["errored", "error"],
    ["ERROR", "error"],
    ["something-new", "neutral"],
    [null, "neutral"],
    [undefined, "neutral"],
  ] as const)("%s is %s", (value, kind) => {
    expect(resultKind(value)).toBe(kind);
  });

  it("never reads an errored trial as a failure: the harness breaking is not the agent misbehaving", () => {
    expect(resultKind("errored")).not.toBe("fail");
  });
});

describe("VerdictChip", () => {
  it("shows the state as words, with a glyph that is hidden from assistive technology", () => {
    const { container } = render(<VerdictChip value="FAIL" />);
    expect(screen.getByText("FAIL").getAttribute("data-result")).toBe("fail");
    expect(container.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
  });

  it("uses a different glyph for each of the four states (not colour alone)", () => {
    const shapes = ["PASS", "FAIL", "INCONCLUSIVE", "errored"].map((value) => {
      const { container, unmount } = render(<VerdictChip value={value} />);
      const shape = container.querySelector("svg")?.innerHTML ?? "";
      unmount();
      return shape;
    });
    expect(new Set(shapes).size).toBe(4);
  });

  it("falls back to a neutral chip for an unknown value, still showing the text", () => {
    render(<VerdictChip value="weird" />);
    expect(screen.getByText("weird").getAttribute("data-result")).toBe("neutral");
  });
});
