import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HealthProvider } from "../api/health";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import { HealthIndicator } from "./HealthIndicator";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  return render(
    <HealthProvider intervalMs={3_600_000}>
      <HealthIndicator />
    </HealthProvider>,
  );
}

const down = { status: "unavailable", database: "unavailable", schema_revision: null, expected_revision: "7751e3481bb0" };
const mismatch = { ...HEALTH_OK, status: "schema_mismatch", schema_revision: "deadbeef0000" };

describe("HealthIndicator", () => {
  it("starts in a neutral checking state", () => {
    fakeApi({ "/health": () => new Promise<Response>(() => undefined) });
    mount();
    expect(screen.getByRole("status").textContent).toContain("Checking API");
  });

  it("shows a connected API with the schema revision", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    mount();
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("API connected"));
    expect(screen.getByRole("status").textContent).toContain("7751e3481bb0");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("explains a schema mismatch", async () => {
    fakeApi({ "/health": json(mismatch, 503) });
    mount();
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Schema mismatch"));
    expect(screen.getByRole("status").textContent).toContain("deadbeef0000");
  });

  it("shows an API that is up with its database down", async () => {
    fakeApi({ "/health": json(down, 503) });
    mount();
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Database unavailable"));
  });

  it("shows an unreachable API (the proxy's empty 500) and retries on request", async () => {
    let healthy = false;
    fakeApi({ "/health": () => (healthy ? json(HEALTH_OK) : new Response("", { status: 500 })) });
    mount();
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("API unreachable"));
    healthy = true;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("API connected"));
  });

  it("never prints raw errors, hosts or stack traces", async () => {
    fakeApi({ "/health": new TypeError("connect ECONNREFUSED 10.1.2.3:5432 user=admin") });
    const view = mount();
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("API unreachable"));
    expect(view.container.textContent).not.toMatch(/ECONNREFUSED|10\.1\.2\.3|admin/);
  });
});
