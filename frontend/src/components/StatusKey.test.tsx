import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { StatusKey } from "./StatusKey";

afterEach(() => cleanup());

describe("StatusKey", () => {
  it("explains the four result states, and how the judge fits in", () => {
    const { container } = render(<StatusKey />);
    const text = container.textContent ?? "";
    expect(container.querySelectorAll("li")).toHaveLength(4);
    // FAIL: critical failures are deterministic; a judge failure also fails a trial but is never critical.
    expect(text).toContain("A critical failure comes only from a deterministic check");
    expect(text).toContain("a failed judge assertion also fails a trial but is never critical and never overrides a deterministic check");
    // ERROR: an invalid judge response is an evaluator error, which says nothing about the agent.
    expect(text).toContain("including an invalid judge response. Says nothing about the agent.");
    expect(text).not.toMatch(/a judge never overrides it|Deterministic checks decide this/);
  });
});
