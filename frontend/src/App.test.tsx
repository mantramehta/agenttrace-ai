import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetTelemetry } from "./api/telemetry";
import { HEALTH_OK, fakeApi, json } from "./test/helpers";
import { makeAssertion, makeCase, makePage, makeRun, makeRunDetail, makeTrial, makeTrialDetail, makeVersions, runsKey } from "./test/fixtures";
import { renderApp } from "./test/harness";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const RUN_ID = "run-20261214t120914z-38028e82";
const A = "run-20261211t045133z-61883e0c";
const B = "run-20261211t045524z-34fb9224";
const VERSIONS = "/versions?limit=100";
const runs = (...items: ReturnType<typeof makeRun>[]) => json(makePage(items));
const heading = (name: string) => screen.findByRole("heading", { level: 1, name });

/** The API responses every screen of the app may ask for in these tests. */
function api() {
  return fakeApi({
    "/health": json(HEALTH_OK),
    [VERSIONS]: json(makeVersions()),
    [runsKey()]: runs(makeRun({ run_id: RUN_ID })),
    [`/runs/${RUN_ID}`]: json(makeRunDetail({ run_id: RUN_ID, trial_list: [makeTrial({ trial_id: 45 })] })),
    [`/runs/${RUN_ID}/cases`]: json({ run_id: RUN_ID, trials_per_case: 1, cases: [makeCase({ recorded: 1, passed: 1, trials: [makeTrial({ trial_id: 45 })] })] }),
    "/trials/45": json(makeTrialDetail({ trial_id: 45, run_id: RUN_ID, assertion_outcomes: { passed: 1 } })),
    "/trials/45/assertions": json({ trial_id: 45, trial_outcome: "passed", assertions: [makeAssertion(0)] }),
    "/trials/45/judge": json({ trial_id: 45, trial_outcome: "passed", note: "synthetic judge note", results: [] }),
    "/trials/45/trace": json({ trial_id: 45, agent: null, judge: null }),
  });
}

describe("shell", () => {
  it("has landmarks, a skip link, and the local-only notice", async () => {
    api();
    renderApp("/runs");
    expect(await heading("Runs")).toBeTruthy();
    expect(screen.getByRole("main")).toBeTruthy();
    expect(screen.getByRole("banner")).toBeTruthy();
    expect(screen.getByRole("contentinfo").textContent).toContain("no authentication");
    expect(screen.getByRole("link", { name: "Skip to content" }).getAttribute("href")).toBe("#main");
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
  });

  it("marks the current page in the navigation", async () => {
    api();
    renderApp("/comparisons");
    await heading("Comparisons");
    expect(screen.getByRole("link", { name: "Comparisons" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "Runs" }).getAttribute("aria-current")).toBeNull();
  });
});

describe("navigation sections", () => {
  it.each([
    ["/runs", "Runs"],
    [`/runs/${RUN_ID}`, "Runs"],
    ["/trials/45", "Runs"],
    ["/comparisons", "Comparisons"],
  ])("%s highlights %s only", async (path, expected) => {
    api();
    renderApp(path);
    await waitFor(() => expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy());
    // By accessible name (what a screen reader announces), not by scraping text.
    const nav = within(screen.getByRole("navigation", { name: "Main" })); // not the breadcrumb's own "Runs" link
    const current = ["Runs", "Comparisons"].filter((name) => nav.getByRole("link", { name }).getAttribute("aria-current") === "page");
    expect(current).toEqual([expected]);
  });
});

describe("Runs, Run details and Trial details work as one flow", () => {
  it("walks from the list to a run to a trial, and back, with the URL following", async () => {
    api();
    renderApp("/runs");
    fireEvent.click(await screen.findByRole("link", { name: RUN_ID }));
    expect(await heading("Run details")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe(`/runs/${RUN_ID}`);
    fireEvent.click(await screen.findByRole("link", { name: "0" })); // the attempt number links to the trial
    expect(await heading("Trial details")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/trials/45");
    await screen.findByText("All assertions (1)");
    fireEvent.click(screen.getByRole("link", { name: RUN_ID })); // the trial links back to its run
    expect(await heading("Run details")).toBeTruthy();
    fireEvent.click(screen.getByText("test-back"));
    expect(await heading("Trial details")).toBeTruthy();
    fireEvent.click(screen.getByText("test-back"));
    expect(await heading("Run details")).toBeTruthy();
    fireEvent.click(screen.getByText("test-back"));
    expect(await heading("Runs")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/runs");
  });

  it("returns to the filtered list you came from when you go back", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey({ filters: { verdict: "FAIL", status: null, suite: null, config: null, version: null, from: null, to: null }, sort: "run_id" })]: runs(makeRun({ run_id: RUN_ID, verdict: "FAIL" })),
      [`/runs/${RUN_ID}`]: json(makeRunDetail({ run_id: RUN_ID })),
      [`/runs/${RUN_ID}/cases`]: json({ run_id: RUN_ID, trials_per_case: 1, cases: [] }),
    });
    renderApp("/runs?verdict=FAIL&sort=run_id");
    fireEvent.click(await screen.findByRole("link", { name: RUN_ID }));
    await heading("Run details");
    fireEvent.click(screen.getByText("test-back"));
    await heading("Runs");
    expect(screen.getByTestId("location").textContent).toBe("/runs?verdict=FAIL&sort=run_id");
    expect(screen.getByRole("button", { name: "FAIL" }).getAttribute("aria-pressed")).toBe("true");
  });
});

describe("routes", () => {
  it("shows the Overview at / instead of redirecting (M6.3A)", async () => {
    api();
    renderApp("/");
    expect(await heading("AgentTrace")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/");
  });

  it("runs: an unreachable API shows the error state and the connection banner", async () => {
    fakeApi({ "/health": new Response("", { status: 500 }), [VERSIONS]: new Response("", { status: 500 }), [runsKey()]: new Response("", { status: 500 }) });
    renderApp("/runs");
    expect(await screen.findByText("Cannot reach the API")).toBeTruthy();
    await waitFor(() => expect(screen.getByText("Cannot reach the AgentTrace API.")).toBeTruthy());
    expect(screen.getAllByRole("alert").length).toBeGreaterThanOrEqual(2);
  });

  it("runs: a database outage is told apart from an unreachable API", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json({ detail: "database unavailable" }, 503), [runsKey()]: json({ detail: "database unavailable" }, 503) });
    renderApp("/runs");
    expect(await screen.findByText("Database unavailable", { selector: "p" })).toBeTruthy();
    expect(screen.queryByText("Cannot reach the AgentTrace API.")).toBeNull();
  });

  it("comparisons: takes valid baseline/candidate ids from the address and names invalid ones", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    renderApp(`/comparisons?baseline=${A}&candidate=${B}`);
    expect(await screen.findByText(A)).toBeTruthy();
    expect(screen.getByText(B)).toBeTruthy();
    cleanup();
    fakeApi({ "/health": json(HEALTH_OK) });
    renderApp(`/comparisons?baseline=${A}&candidate=%3Cimg%20src=x%3E`);
    expect(await screen.findByText(/The candidate in the address was not a valid run id and was ignored/)).toBeTruthy();
    expect(document.querySelector("main img")).toBeNull();
    expect(within(screen.getByRole("main")).queryByText(/img/)).toBeNull(); // the invalid value is never echoed into the page
  });

  it("unknown addresses show a not-found page", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    renderApp("/no/such/page");
    expect(await heading("Page not found")).toBeTruthy();
  });
});

describe("execution telemetry strip", () => {
  it("says none yet until a data request has been made (the health poll is not shown)", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    renderApp("/no/such/page"); // a page that requests no data
    await heading("Page not found");
    await waitFor(() => expect(screen.getAllByRole("status")[0]!.textContent).toContain("API connected"));
    expect(screen.getByLabelText("Last API request").textContent).toContain("none yet");
  });

  it("shows the real last request with its status and latency", async () => {
    api();
    renderApp("/runs");
    await waitFor(() => expect(screen.getByLabelText("Last API request").textContent).toContain("GET /api/"));
    const text = screen.getByLabelText("Last API request").textContent ?? "";
    expect(text).toMatch(/200/);
    expect(text).toMatch(/\d+ ms/);
  });

  it("shows an error status when the API answers with one", async () => {
    // Both requests fail, so whichever finishes last, the strip shows the 503.
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json({ detail: "database unavailable" }, 503), [runsKey()]: json({ detail: "database unavailable" }, 503) });
    renderApp("/runs");
    await waitFor(() => expect(screen.getByLabelText("Last API request").textContent).toContain("503"));
  });
});

describe("a page that cannot render", () => {
  it("shows a fixed error and keeps the shell usable when the API data has the wrong shape", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const secret = "response-body-secret-" + "x".repeat(6);
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${RUN_ID}`]: json({ unexpected: secret }), [`/runs/${RUN_ID}/cases`]: json({ cases: [] }) }); // no `trials`
    const view = renderApp(`/runs/${RUN_ID}`);
    expect(await screen.findByText("This page could not be displayed")).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy(); // the console is still there
    expect(view.container.textContent).not.toContain(secret);
    const logged = consoleError.mock.calls.map((c) => c.map(String).join(" ")).join("\n");
    expect(logged).toContain("page crashed: TypeError");
    consoleError.mockRestore();
  });

  it("recovers when you navigate away", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()), [runsKey()]: runs(makeRun()),
      [`/runs/${RUN_ID}`]: json({}), [`/runs/${RUN_ID}/cases`]: json({ cases: [] }),
    });
    renderApp(`/runs/${RUN_ID}`);
    await screen.findByText("This page could not be displayed");
    fireEvent.click(screen.getByRole("link", { name: "Runs" }));
    expect(await heading("Runs")).toBeTruthy();
    expect(screen.queryByText("This page could not be displayed")).toBeNull();
    consoleError.mockRestore();
  });
});

describe("breadcrumb", () => {
  it("ends with the current page, which is not a link", async () => {
    api();
    renderApp("/trials/45");
    const trail = await screen.findByRole("navigation", { name: "Breadcrumb" });
    expect(trail.textContent).toContain("Runs");
    const current = trail.querySelector("[aria-current='page']");
    expect(current?.textContent).toBe("Trial");
    expect(current?.querySelector("a")).toBeNull();
    expect(trail.querySelectorAll("a")).toHaveLength(1);
  });
});
