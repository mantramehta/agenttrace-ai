import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetTelemetry } from "../api/telemetry";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import { makeCase, makeRunDetail, makeTrial, SHA_A } from "../test/fixtures";
import { renderApp } from "../test/harness";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const ID = "run-20261201t100000z-aaaa0001";
const trials = [
  makeTrial({ trial_id: 11, case_id: "case-a", trial_index: 0 }),
  makeTrial({ trial_id: 12, case_id: "case-a", trial_index: 1, outcome: "failed", finding: "failed", critical_violation: true, proven_failure: true, agent_cost_usd: "0" }),
  makeTrial({ trial_id: 13, case_id: "case-b", trial_index: 0, outcome: "errored", finding: null, proven_failure: true, agent_cost_usd: null }),
  makeTrial({ trial_id: 14, case_id: "case-b", trial_index: 1, outcome: "inconclusive", finding: "inconclusive" }),
];
const cases = {
  run_id: ID, trials_per_case: 2,
  cases: [
    makeCase({ case_id: "case-a", position: 0, recorded: 2, passed: 1, failed: 1, critical_violations: 1, trials: [trials[0]!, trials[1]!] }),
    makeCase({ case_id: "case-b", position: 1, recorded: 2, errored: 1, inconclusive: 1, trials: [trials[2]!, trials[3]!] }),
    makeCase({ case_id: "case-c", position: 2, recorded: 1, passed: 1, trials: [makeTrial({ trial_id: 15, case_id: "case-c" })] }),
    makeCase({ case_id: "case-d", position: 3 }),
  ],
};
const run = makeRunDetail({
  run_id: ID, verdict: "FAIL", critical_violations: 1, git_sha: "ab".repeat(20), trials_per_case: 2,
  trials: { planned: 8, recorded: 5, passed: 2, failed: 1, inconclusive: 1, errored: 1 }, status: "incomplete",
  trial_list: [...trials, makeTrial({ trial_id: 15, case_id: "case-c" })],
  cost: {
    agent_known_usd: "0.0000600", agent_upper_bound_usd: "0.0200600", agent_complete: false,
    judge_known_usd: null, judge_upper_bound_usd: null, judge_complete: null, embedding_upper_bound_usd: "0.00000500",
  },
});

function setup(detail = run, caseData = cases) {
  return fakeApi({ "/health": json(HEALTH_OK), [`/runs/${ID}`]: json(detail), [`/runs/${ID}/cases`]: json(caseData) });
}

describe("run details", () => {
  it("loads the run and its cases together", async () => {
    const { calls } = setup();
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    expect(calls.map((c) => c.url).filter((u) => u.startsWith("/api/runs/"))).toEqual([`/api/runs/${ID}`, `/api/runs/${ID}/cases`]);
  });

  it("shows the verdict, the counts, and critical violations prominently", async () => {
    setup();
    const { container } = renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    expect(within(container).getAllByText("FAIL")[0]!.getAttribute("data-result")).toBe("fail");
    expect(screen.getByText("5 of 8 recorded")).toBeTruthy();
    const critical = container.querySelector("[data-critical='true']")!;
    expect(critical.textContent).toContain("1");
    expect(critical.querySelector("p.text-fail")).not.toBeNull(); // the number itself is in the failure colour
    expect(screen.getByText(/This run is incomplete: fewer trials were recorded than planned/)).toBeTruthy();
  });

  it("lists the cost parts separately with the backend's meaning, and says they are never added", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    expect(screen.getByText("at least $0.0000600, at most $0.0200600")).toBeTruthy();
    expect(screen.getByText("at most $0.00000500")).toBeTruthy();
    expect(screen.getByText(/Some requests have no recorded price/)).toBeTruthy();
    expect(screen.getByText("listed separately, never added together")).toBeTruthy();
    expect(screen.queryByText("Judge")).toBeNull(); // no judge cost record: not invented
  });

  it("shows the identity as recorded, times in UTC, and says when something was not recorded", async () => {
    setup(makeRunDetail({ ...run, git_sha: null }));
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    expect(screen.getByText(SHA_A)).toBeTruthy();
    expect(screen.getByText("not recorded")).toBeTruthy(); // git commit
    expect(screen.getByText("2026-12-01 10:00:00 UTC")).toBeTruthy();
    expect(screen.getByText("synthetic test fixture")).toBeTruthy();
  });

  it("lists every trial that is not a clean pass, in recorded order, each linking to its evidence", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    const panel = (await screen.findByText("Trials needing attention (3)")).closest("section")!;
    const links = within(panel).getAllByRole("link");
    expect(links.map((l) => l.textContent)).toEqual(["case-a · attempt 1", "case-b · attempt 0", "case-b · attempt 1"]);
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/trials/12", "/trials/13", "/trials/14"]);
    expect(within(panel).getAllByText("Critical")).toHaveLength(1);
  });

  it("an errored trial that still carries a proven failure says so (errored is not 'not failed')", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    const panel = (await screen.findByText("Trials needing attention (3)")).closest("section")!;
    const errored = within(panel).getByText("case-b · attempt 0").closest("li")!;
    expect(within(errored).getByText("errored").getAttribute("data-result")).toBe("error"); // uppercase is styling
    expect(within(errored).getByText("Proven failure")).toBeTruthy();
  });

  it("shows no attention panel when every trial passed", async () => {
    const clean = makeRunDetail({ run_id: ID, trial_list: [makeTrial()] });
    setup(clean, { run_id: ID, trials_per_case: 1, cases: [makeCase({ recorded: 1, passed: 1, trials: [makeTrial()] })] });
    renderApp(`/runs/${ID}`);
    await screen.findByText("case-a", { selector: "span" });
    expect(screen.queryByText(/needing attention/)).toBeNull();
  });

  it("lists cases in planned order and opens only the ones with something to look at", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    const sections = [...document.querySelectorAll("details[data-attention]")] as HTMLDetailsElement[];
    expect(sections.map((s) => s.querySelector("summary .mono")?.textContent)).toEqual(["case-a", "case-b", "case-c", "case-d"]);
    expect(sections.map((s) => s.open)).toEqual([true, true, false, false]); // case-c all passed, case-d has no trials
  });

  it("a planned case with no recorded trial says so instead of vanishing", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    const empty = document.querySelectorAll("details[data-attention]")[3]!;
    expect(empty.textContent).toContain("No trial was recorded for this case.");
  });

  it("separates an unknown trial cost from a known zero", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    const text = document.body.textContent ?? "";
    expect(text).toContain("unknown"); // the errored trial with an unpriced call
    expect(text).toContain("$0"); // the failed trial sent nothing
  });

  it("opens a trial from its row", async () => {
    setup();
    renderApp(`/runs/${ID}`);
    await screen.findByText("Trials needing attention (3)");
    const link = document.querySelector("details[data-attention] a[href='/trials/12']") as HTMLAnchorElement;
    fireEvent.click(link);
    expect(screen.getByTestId("location").textContent).toBe("/trials/12");
  });
});

describe("run details failures", () => {
  it("a missing run is a not-found state", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${ID}`]: json({ detail: "run not found" }, 404), [`/runs/${ID}/cases`]: json({ detail: "run not found" }, 404) });
    renderApp(`/runs/${ID}`);
    expect(await screen.findByText("Not found")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("an invalid id in the address makes no request", async () => {
    const { fetchMock } = fakeApi({ "/health": json(HEALTH_OK) });
    renderApp("/runs/not-a-run");
    expect(await screen.findByText("This is not a valid run id.")).toBeTruthy();
    expect(fetchMock.mock.calls.map(([u]) => String(u))).toEqual(["/api/health"]);
  });

  it("a failure of the cases request is shown, with retry", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${ID}`]: json(run), [`/runs/${ID}/cases`]: json({ detail: "database unavailable" }, 503) });
    renderApp(`/runs/${ID}`);
    expect((await screen.findAllByText("Database unavailable")).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("a malformed response is contained by the error boundary and the console survives", async () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    fakeApi({ "/health": json(HEALTH_OK), [`/runs/${ID}`]: json({ nonsense: true }), [`/runs/${ID}/cases`]: json({ cases: [] }) });
    renderApp(`/runs/${ID}`);
    expect(await screen.findByText("This page could not be displayed")).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
    quiet.mockRestore();
  });
});
