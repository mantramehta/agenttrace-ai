import { describe, expect, it } from "vitest";
import { parseRunId, parseTrialId, routes } from "./routes";

describe("ids from the address bar", () => {
  it("accepts only real run ids", () => {
    expect(parseRunId("run-20261214t120914z-38028e82")).toBe("run-20261214t120914z-38028e82");
    for (const bad of [undefined, "", "run-1", "run-20261214t120914z-38028E82", "../etc/passwd", "run-20261214t120914z-38028e82/x"]) {
      expect(parseRunId(bad)).toBeNull();
    }
  });

  it("accepts only positive whole trial ids", () => {
    expect(parseTrialId("45")).toBe(45);
    for (const bad of [undefined, "", "0", "-1", "1.5", "1e3", "007", "45abc", " 45", "99999999999999999999"]) {
      expect(parseTrialId(bad)).toBeNull();
    }
  });
});

describe("routes", () => {
  it("builds links, encoding what it must", () => {
    expect(routes.run("run-a/b")).toBe("/runs/run-a%2Fb");
    expect(routes.trial(3)).toBe("/trials/3");
    expect(routes.comparisons()).toBe("/comparisons");
    expect(routes.comparisons("run-a", "run-b")).toBe("/comparisons?baseline=run-a&candidate=run-b");
  });
});
