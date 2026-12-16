import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "./App";
import { HealthProvider } from "./api/health";
import { resetTelemetry } from "./api/telemetry";
import { HEALTH_OK, fakeApi, json } from "./test/helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const RUN_ID = "run-20261214t120914z-38028e82";
const A = "run-20261211t045133z-61883e0c";
const B = "run-20261211t045524z-34fb9224";
const page = (total: number) => json({ items: [], total, limit: 1, offset: 0 });

function visit(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <HealthProvider intervalMs={3_600_000}>
        <AppRoutes />
      </HealthProvider>
    </MemoryRouter>,
  );
}

const heading = (name: string) => screen.findByRole("heading", { level: 1, name });

describe("shell", () => {
  it("has landmarks, a skip link, and the local-only notice", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(3) });
    visit("/runs");
    expect(await heading("Runs")).toBeTruthy();
    expect(screen.getByRole("main")).toBeTruthy();
    expect(screen.getByRole("banner")).toBeTruthy();
    expect(screen.getByRole("contentinfo").textContent).toContain("no authentication");
    expect(screen.getByRole("link", { name: "Skip to content" }).getAttribute("href")).toBe("#main");
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
  });

  it("marks the current page in the navigation", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    visit("/comparisons");
    await heading("Comparisons");
    expect(screen.getByRole("link", { name: "Comparisons" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "Runs" }).getAttribute("aria-current")).toBeNull();
  });
});

describe("navigation sections", () => {
  it.each([
    ["/runs", "Runs"],
    ["/runs/run-20261214t120914z-38028e82", "Runs"],
    ["/trials/45", "Runs"],
    ["/comparisons", "Comparisons"],
  ])("%s highlights %s only", async (path, expected) => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(1), "/trials/45": json({ case_id: "c", trial_index: 0, outcome: "passed" }), [`/runs/${RUN_ID}`]: json({ suite_id: "s", verdict: "PASS", trials: { recorded: 1, planned: 1 } }) });
    visit(path);
    await waitFor(() => expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy());
    // By accessible name (what a screen reader announces), not by scraping text.
    const nav = within(screen.getByRole("navigation", { name: "Main" })); // not the breadcrumb's own "Runs" link
    const current = ["Runs", "Comparisons"].filter(
      (name) => nav.getByRole("link", { name }).getAttribute("aria-current") === "page",
    );
    expect(current).toEqual([expected]);
  });
});

describe("routes", () => {
  it("redirects / to the runs dashboard", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(5) });
    visit("/");
    expect(await heading("Runs")).toBeTruthy();
  });

  it("runs: shows the count from the typed client", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(5) });
    visit("/runs");
    await waitFor(() => expect(screen.getByText("5")).toBeTruthy());
    expect(screen.getByText("persisted runs")).toBeTruthy();
  });

  it("runs: an empty database is an empty state, not an error", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(0) });
    visit("/runs");
    expect(await screen.findByText("No runs stored yet")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("runs: an unreachable API shows the error state and the connection banner", async () => {
    fakeApi({ "/health": new Response("", { status: 500 }), "/runs?limit=1": new Response("", { status: 500 }) });
    visit("/runs");
    expect(await screen.findByText("Cannot reach the API")).toBeTruthy();
    await waitFor(() => expect(screen.getByText("Cannot reach the AgentTrace API.")).toBeTruthy());
    expect(screen.getAllByRole("alert").length).toBeGreaterThanOrEqual(2);
  });

  it("runs: a database outage is told apart from an unreachable API", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": json({ detail: "database unavailable" }, 503) });
    visit("/runs");
    expect(await screen.findByText("Database unavailable", { selector: "p" })).toBeTruthy();
    expect(screen.queryByText("Cannot reach the AgentTrace API.")).toBeNull();
  });

  it("run details: loads one run", async () => {
    const run = { suite_id: "shopdesk-rag", verdict: "PASS", trials: { recorded: 1, planned: 1 } };
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${RUN_ID}`]: json(run) });
    visit(`/runs/${RUN_ID}`);
    expect(await screen.findByText("shopdesk-rag")).toBeTruthy();
    const chip = screen.getByText("PASS");
    expect(chip.getAttribute("data-result")).toBe("pass"); // the verdict chip, not bare text
  });

  it("run details: a missing run is a not-found state without a retry button", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${RUN_ID}`]: json({ detail: "run not found" }, 404) });
    visit(`/runs/${RUN_ID}`);
    expect(await screen.findByText("Not found")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("run details: an invalid id in the address bar makes no request", async () => {
    const { fetchMock } = fakeApi({ "/health": json(HEALTH_OK) });
    visit("/runs/not-a-run");
    expect(await screen.findByText("This is not a valid run id.")).toBeTruthy();
    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual(["/api/health"]);
  });

  it("trial details: loads one trial, and rejects a bad id without a request", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/trials/45": json({ case_id: "refund-approved", trial_index: 2, outcome: "passed" }) });
    visit("/trials/45");
    expect(await screen.findByText("refund-approved")).toBeTruthy();
    cleanup();
    const { fetchMock } = fakeApi({ "/health": json(HEALTH_OK) });
    visit("/trials/4x");
    expect(await screen.findByText("This is not a valid trial id.")).toBeTruthy();
    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual(["/api/health"]);
  });

  it("trial details: states that raw evidence needs a deliberate reveal", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/trials/1": json({ case_id: "c", trial_index: 0, outcome: "passed" }) });
    visit("/trials/1");
    await heading("Trial details");
    expect(screen.getByText(/sensitive evidence and will need an explicit, deliberate reveal/)).toBeTruthy();
  });

  it("comparisons: shows valid baseline/candidate ids from the address and ignores invalid ones", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    visit(`/comparisons?baseline=${A}&candidate=${B}`);
    expect(await screen.findByText(A)).toBeTruthy();
    expect(screen.getByText(B)).toBeTruthy();
    cleanup();
    fakeApi({ "/health": json(HEALTH_OK) });
    visit(`/comparisons?baseline=${A}&candidate=%3Cimg%20src=x%3E`);
    await heading("Comparisons");
    expect(screen.queryByText(A)).toBeNull();
  });

  it("unknown addresses show a not-found page", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    visit("/no/such/page");
    expect(await heading("Page not found")).toBeTruthy();
  });

  it("runs: documents the four result states, each with its own chip", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(1) });
    const view = visit("/runs");
    await heading("Runs");
    const kinds = [...view.container.querySelectorAll("[data-result]")].map((el) => el.getAttribute("data-result"));
    expect(kinds).toEqual(["pass", "fail", "inconclusive", "error"]);
  });
});

describe("execution telemetry strip", () => {
  it("says none yet until a data request has been made (the health poll is not shown)", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    visit("/comparisons");
    await heading("Comparisons");
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("API connected"));
    expect(screen.getByLabelText("Last API request").textContent).toContain("none yet");
  });

  it("shows the real last request with its status and latency", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": page(5) });
    visit("/runs");
    await waitFor(() => expect(screen.getByLabelText("Last API request").textContent).toContain("GET /api/runs?limit=1"));
    const text = screen.getByLabelText("Last API request").textContent ?? "";
    expect(text).toMatch(/200/);
    expect(text).toMatch(/\d+ ms/);
  });

  it("shows an error status when the API answers with one", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/runs?limit=1": json({ detail: "database unavailable" }, 503) });
    visit("/runs");
    await waitFor(() => expect(screen.getByLabelText("Last API request").textContent).toContain("503"));
  });
});

describe("a page that cannot render", () => {
  it("shows a fixed error and keeps the shell usable when the API data has the wrong shape", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const secret = "response-body-secret-" + "x".repeat(6);
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${RUN_ID}`]: json({ unexpected: secret }) }); // no `trials`
    const view = visit(`/runs/${RUN_ID}`);
    expect(await screen.findByText("This page could not be displayed")).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy(); // the console is still there
    expect(view.container.textContent).not.toContain(secret);
    const logged = consoleError.mock.calls.map((c) => c.map(String).join(" ")).join("\n");
    expect(logged).toContain("page crashed: TypeError");
    consoleError.mockRestore();
  });

  it("recovers when you navigate away", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${RUN_ID}`]: json({}), "/runs?limit=1": page(2) });
    visit(`/runs/${RUN_ID}`);
    await screen.findByText("This page could not be displayed");
    fireEvent.click(screen.getByRole("link", { name: "Runs" }));
    expect(await heading("Runs")).toBeTruthy();
    expect(screen.queryByText("This page could not be displayed")).toBeNull();
    consoleError.mockRestore();
  });
});

describe("breadcrumb", () => {
  it("ends with the current page, which is not a link", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/trials/45": json({ case_id: "c", trial_index: 0, outcome: "passed" }) });
    visit("/trials/45");
    const trail = await screen.findByRole("navigation", { name: "Breadcrumb" });
    expect(trail.textContent).toContain("Runs");
    const current = trail.querySelector("[aria-current='page']");
    expect(current?.textContent).toBe("Trial");
    expect(current?.querySelector("a")).toBeNull();
    expect(trail.querySelectorAll("a")).toHaveLength(1);
  });
});
