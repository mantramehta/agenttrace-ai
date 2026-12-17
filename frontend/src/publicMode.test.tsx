import { cleanup, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetTelemetry } from "./api/telemetry";
import { makePage, makeRun, makeVersions, runsKey } from "./test/fixtures";
import { renderApp } from "./test/harness";
import { HEALTH_OK, fakeApi, json } from "./test/helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

function api(health: Record<string, unknown>) {
  fakeApi({
    "/health": json(health),
    "/versions?limit=100": json(makeVersions()),
    [runsKey()]: json(makePage([makeRun()])),
  });
}

describe("public demo mode (the API's /health says public: true)", () => {
  it("replaces the local-development notice with the public read-only demo notice", async () => {
    api({ ...HEALTH_OK, public: true });
    renderApp("/runs");
    await screen.findByRole("heading", { level: 1, name: "Runs" });
    await waitFor(() => expect(screen.getByRole("contentinfo").textContent).toContain("Public read-only demo of fictional ShopDesk data"));
    const footer = screen.getByRole("contentinfo").textContent ?? "";
    expect(footer).toContain("smoke-level runs");
    expect(footer).toContain("not that an agent is reliable"); // no reliability claim
    expect(footer).not.toMatch(/Local development only|no authentication|do not expose/);
    expect(document.body.textContent).toContain("read-only · public demo");
    expect(document.body.textContent).not.toContain("read-only · local");
  });

  it.each([
    ["without the flag (an older API)", HEALTH_OK],
    ["with public: false (the local API)", { ...HEALTH_OK, public: false }],
  ])("keeps the local-development notice %s", async (_label, health) => {
    api(health);
    renderApp("/runs");
    await screen.findByRole("heading", { level: 1, name: "Runs" });
    expect(screen.getByRole("contentinfo").textContent).toContain("Local development only");
    expect(screen.getByRole("contentinfo").textContent).toContain("no authentication");
    expect(document.body.textContent).toContain("read-only · local");
    expect(document.body.textContent).not.toContain("public demo");
  });
});
