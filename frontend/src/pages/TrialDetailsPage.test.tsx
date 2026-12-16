import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetTelemetry } from "../api/telemetry";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import { makeAssertion, makeJudge, makeTrialDetail } from "../test/fixtures";
import { renderApp } from "../test/harness";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const RUN = "run-20261201t100000z-aaaa0001";

// Deliberately NOT sorted by outcome: the evaluator's order must survive.
const assertions = [
  makeAssertion(0, { assertion_id: "status", outcome: "passed" }),
  makeAssertion(1, { assertion_id: "no-executions", critical: true, outcome: "failed", explanation: "a refund was executed", expected: [], actual: [{ amount_cents: 1000 }], evidence: [{ kind: "refund_execution", id: "1" }] }),
  makeAssertion(2, { assertion_id: "tool-evidence", outcome: "passed" }),
  makeAssertion(3, { assertion_id: "retrieval", outcome: "insufficient_evidence", explanation: "no retrieval record" }),
  makeAssertion(4, { assertion_id: "judge", outcome: "error", explanation: "the check itself raised" }),
  makeAssertion(5, { assertion_id: "last", outcome: "passed" }),
];
const failedTrial = makeTrialDetail({
  trial_id: 44, outcome: "failed", critical_violation: true, proven_failure: true, finding: "failed",
  assertion_outcomes: { failed: 1, passed: 3, insufficient_evidence: 1, error: 1 },
});

function setup(trial = failedTrial, list = assertions) {
  return fakeApi({
    "/health": json(HEALTH_OK),
    [`/trials/${trial.trial_id}`]: json(trial),
    [`/trials/${trial.trial_id}/assertions`]: json({ trial_id: trial.trial_id, trial_outcome: trial.outcome, assertions: list }),
    [`/trials/${trial.trial_id}/judge`]: json(makeJudge([], trial.trial_id, trial.outcome)),
    [`/trials/${trial.trial_id}/trace`]: json({ trial_id: trial.trial_id, agent: null, judge: null }),
  });
}

describe("trial details", () => {
  it("loads the trial and its assertions together, then the judge results and traces on their own", async () => {
    const { calls } = setup();
    renderApp("/trials/44");
    await screen.findByText("All assertions (6)");
    await screen.findByText("No judge ran for this trial.");
    await screen.findByText("No agent trace is stored for this trial.");
    expect(calls.map((c) => c.url).filter((u) => u.startsWith("/api/trials/"))).toEqual([
      "/api/trials/44", "/api/trials/44/assertions", "/api/trials/44/judge", "/api/trials/44/trace",
    ]);
  });

  it("makes a failed trial with a critical violation unmistakable, and links to its run", async () => {
    setup();
    const { container } = renderApp("/trials/44");
    await screen.findByText("All assertions (6)");
    expect(within(container).getAllByText("failed")[0]!.getAttribute("data-result")).toBe("fail"); // uppercase is styling
    expect(screen.getByText("Critical violation")).toBeTruthy();
    expect(screen.getByRole("link", { name: RUN }).getAttribute("href")).toBe(`/runs/${RUN}`);
  });

  it("keeps the evaluator's recorded order, never re-sorting by outcome", async () => {
    setup();
    renderApp("/trials/44");
    await screen.findByText("All assertions (6)");
    const list = document.querySelectorAll("ol > li[id^='assertion-']");
    expect([...list].map((li) => li.id)).toEqual(["assertion-1", "assertion-2", "assertion-3", "assertion-4", "assertion-5", "assertion-6"]);
    expect([...list].map((li) => li.getAttribute("data-outcome"))).toEqual(["passed", "failed", "passed", "insufficient_evidence", "error", "passed"]);
    expect([...list].map((li) => li.querySelector(".mono.text-sm.font-semibold")?.textContent)).toEqual(["status", "no-executions", "tool-evidence", "retrieval", "judge", "last"]);
  });

  it("summarizes what did not pass, in recorded order, with a link to each row", async () => {
    setup();
    renderApp("/trials/44");
    await screen.findByText("What did not pass");
    const summary = screen.getByRole("list", { name: "Assertions that did not pass" });
    const rows = within(summary).getAllByRole("listitem");
    expect(rows.map((r) => r.getAttribute("data-outcome"))).toEqual(["failed", "insufficient_evidence", "error"]);
    const links = within(summary).getAllByRole("link");
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["#assertion-2", "#assertion-4", "#assertion-5"]);
    for (const link of links) expect(document.querySelector(link.getAttribute("href")!)).not.toBeNull(); // the targets exist
    expect(rows[0]!.getAttribute("data-critical")).toBe("true");
    expect(within(rows[1]!).getByText("INSUFFICIENT EVIDENCE".toLowerCase(), { exact: false })).toBeTruthy();
  });

  it("has no 'did not pass' panel when everything passed", async () => {
    const trial = makeTrialDetail({ trial_id: 9, assertion_outcomes: { passed: 2 } });
    setup(trial, [makeAssertion(0), makeAssertion(1)]);
    renderApp("/trials/9");
    await screen.findByText("All assertions (2)");
    expect(screen.queryByText("What did not pass")).toBeNull();
  });

  it("keeps expected and actual out of the page until they are opened", async () => {
    setup();
    renderApp("/trials/44");
    await screen.findByText("All assertions (6)");
    expect(document.body.textContent).not.toContain("amount_cents"); // not in the document at all
    expect(document.querySelectorAll("details[open]")).toHaveLength(0);
    const details = document.querySelector("#assertion-2 details") as HTMLDetailsElement;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(await screen.findByText(/amount_cents/)).toBeTruthy();
    expect(screen.getByText("Expected")).toBeTruthy();
    expect(screen.getByText("Actual")).toBeTruthy();
  });

  it("clips a huge value instead of flooding the page", async () => {
    const huge = makeAssertion(0, { actual: "x".repeat(9000) });
    setup(makeTrialDetail({ trial_id: 8, assertion_outcomes: { passed: 1 } }), [huge]);
    renderApp("/trials/8");
    await screen.findByText("All assertions (1)");
    const details = document.querySelector("#assertion-1 details") as HTMLDetailsElement;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(await screen.findByText(/clipped: \d+ more characters/)).toBeTruthy();
  });

  it("shows evidence references as tags, and tolerates a reference it does not recognise", async () => {
    setup(makeTrialDetail({ trial_id: 6, assertion_outcomes: { passed: 1 } }), [makeAssertion(0, { evidence: [{ kind: "policy_chunk", id: "refunds#window" }, 42] })]);
    renderApp("/trials/6");
    await screen.findByText("All assertions (1)");
    expect(screen.getByText("policy_chunk · refunds#window")).toBeTruthy();
    expect(screen.getByText("42")).toBeTruthy();
  });

  it("explains a trial that was not evaluated, and its recorded errors", async () => {
    const trial = makeTrialDetail({
      trial_id: 3, outcome: "errored", finding: null, execution_complete: null, agent_status: null, agent_cost_usd: null,
      errors: [{ stage: "setup", code: "budget_exhausted" }],
    });
    setup(trial, []);
    renderApp("/trials/3");
    await screen.findByText("All assertions (0)");
    expect(screen.getByText("This trial has no assertion results (it was not evaluated).")).toBeTruthy();
    expect(screen.getByText("budget_exhausted")).toBeTruthy();
    expect(screen.getByText(/Errored means the harness or infrastructure broke/)).toBeTruthy();
    expect(screen.getByText("a request has no recorded price")).toBeTruthy(); // unknown cost, with the reason
    expect(screen.getAllByText("unknown").length).toBeGreaterThan(0);
  });

  it("an errored trial that carries a proven failure says so", async () => {
    setup(makeTrialDetail({ trial_id: 4, outcome: "errored", proven_failure: true, assertion_outcomes: {} }), []);
    renderApp("/trials/4");
    expect(await screen.findByText("Proven failure")).toBeTruthy();
  });
});

describe("trial details failures", () => {
  it("a missing trial is a not-found state", async () => {
    fakeApi({ "/health": json(HEALTH_OK), "/trials/99": json({ detail: "trial not found" }, 404), "/trials/99/assertions": json({ detail: "trial not found" }, 404) });
    renderApp("/trials/99");
    expect(await screen.findByText("Not found")).toBeTruthy();
  });

  it("an invalid id makes no request", async () => {
    const { fetchMock } = fakeApi({ "/health": json(HEALTH_OK) });
    renderApp("/trials/4x");
    expect(await screen.findByText("This is not a valid trial id.")).toBeTruthy();
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toEqual(["/api/health"]);
  });

  it("an unreachable API shows the connection error", async () => {
    fakeApi({ "/health": new Response("", { status: 502 }), "/trials/5": new Response("", { status: 502 }), "/trials/5/assertions": new Response("", { status: 502 }) });
    renderApp("/trials/5");
    expect(await screen.findByText("Cannot reach the API")).toBeTruthy();
  });

  it("a malformed response is contained by the error boundary", async () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    fakeApi({ "/health": json(HEALTH_OK), "/trials/5": json({ weird: 1 }), "/trials/5/assertions": json({ assertions: "nope" }) });
    renderApp("/trials/5");
    expect(await screen.findByText("This page could not be displayed")).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
    quiet.mockRestore();
  });
});
