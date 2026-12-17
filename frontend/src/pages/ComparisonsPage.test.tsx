import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ComparisonView } from "../api/types";
import { resetTelemetry } from "../api/telemetry";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import {
  makeAssertionDiff,
  makeCase,
  makeCaseDiff,
  makeComparison,
  makePage,
  makeRun,
  makeRunDetail,
  makeSide,
  makeTrial,
  RUN_BASE,
  RUN_CAND,
} from "../test/fixtures";
import { renderApp } from "../test/harness";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const RUN_OTHER = "run-20261203t100000z-cccc0003";
const SUITE = "synthetic-suite";
const listKey = (suite: string | null, offset = 0, limit = 20) => `/runs?${suite ? `suite_id=${suite}&` : ""}sort=-started_at&limit=${limit}&offset=${offset}`;
const cmpKey = (b: string, c: string) => `/comparisons?baseline=${b}&candidate=${c}`;
const location = () => screen.getByTestId("location").textContent;
const page = (b?: string, c?: string) => `/comparisons${b || c ? "?" : ""}${b ? `baseline=${b}` : ""}${b && c ? "&" : ""}${c ? `candidate=${c}` : ""}`;

const runs = [
  makeRun({ run_id: RUN_CAND, started_at: "2026-12-02T10:00:00Z" }),
  makeRun({ run_id: RUN_BASE, verdict: "FAIL" }),
  makeRun({ run_id: RUN_OTHER, suite_id: "other-suite" }),
];
const cases = (runId: string, trialId: number, outcome = "passed") => ({
  run_id: runId,
  trials_per_case: 1,
  cases: [makeCase({ case_id: "case-a", recorded: 1, trials: [makeTrial({ trial_id: trialId, case_id: "case-a", outcome })] })],
});

/** The responses a full selection-and-compare session can ask for. */
function standard(extra: Record<string, Response | (() => Response | Promise<Response>)> = {}, view: ComparisonView = makeComparison()) {
  return fakeApi({
    "/health": json(HEALTH_OK),
    [listKey(null)]: json(makePage(runs, 45)),
    [listKey(null, 20)]: json(makePage([makeRun({ run_id: "run-20261101t100000z-dddd0004" })], 45, { offset: 20 })),
    [listKey(SUITE)]: json(makePage(runs.slice(0, 2), 2)),
    [`/runs/${RUN_BASE}`]: json(makeRunDetail({ run_id: RUN_BASE, verdict: "FAIL" })),
    [`/runs/${RUN_CAND}`]: json(makeRunDetail({ run_id: RUN_CAND })),
    [`/runs/${RUN_OTHER}`]: json(makeRunDetail({ run_id: RUN_OTHER, suite_id: "other-suite" })),
    [`/runs/${RUN_BASE}/cases`]: json(cases(RUN_BASE, 11, "failed")),
    [`/runs/${RUN_CAND}/cases`]: json(cases(RUN_CAND, 21)),
    [cmpKey(RUN_BASE, RUN_CAND)]: json(view),
    [cmpKey(RUN_CAND, RUN_BASE)]: json(makeComparison({ a: makeSide({ run_id: RUN_CAND }), b: makeSide({ label: "candidate", run_id: RUN_BASE }) })),
    ...extra,
  });
}

const compareCalls = (calls: { url: string }[]) => calls.map((c) => c.url).filter((u) => u.startsWith("/api/comparisons"));
const pickerRow = (runId: string) => document.querySelector(`[data-run='${runId}']`) as HTMLElement;

describe("choosing runs", () => {
  it("lists stored runs one page at a time and says how many there are", async () => {
    const { calls } = standard();
    renderApp("/comparisons");
    await screen.findByText(RUN_OTHER);
    expect(screen.getByText(/Showing/).textContent).toBe("Showing 1–20 of 45"); // never presented as the whole list
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("run-20261101t100000z-dddd0004")).toBeTruthy();
    expect(calls.map((c) => c.url)).toContain(`/api${listKey(null, 20)}`);
    expect(compareCalls(calls)).toEqual([]); // nothing is compared until both are chosen
    expect(screen.getByText("Choose a baseline and a candidate to compare. Nothing is compared until both are chosen.")).toBeTruthy();
  });

  it("puts each choice in the address, in baseline/candidate order, and narrows the list to the chosen run's suite", async () => {
    const { calls } = standard();
    renderApp("/comparisons");
    await screen.findByText(RUN_OTHER);
    fireEvent.click(screen.getByRole("button", { name: `Use ${RUN_BASE} as baseline` }));
    expect(location()).toBe(page(RUN_BASE));
    expect(await screen.findByText(/Showing runs of suite/)).toBeTruthy();
    await vi.waitFor(() => expect(calls.map((c) => c.url)).toContain(`/api${listKey(SUITE)}`));
    await screen.findByText((_, el) => el?.tagName === "P" && el.textContent === "Showing 1–2 of 2");
    // The run already chosen as baseline cannot also be the candidate.
    const own = within(pickerRow(RUN_BASE)).getByRole("button", { name: `Use ${RUN_BASE} as candidate` }) as HTMLButtonElement;
    expect(own.disabled).toBe(true);
    expect(within(pickerRow(RUN_BASE)).getByRole("button", { name: `Use ${RUN_BASE} as baseline` }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: `Use ${RUN_CAND} as candidate` }));
    expect(location()).toBe(page(RUN_BASE, RUN_CAND));
    await screen.findByText("No observed regression in 1 case");
    expect(compareCalls(calls)).toEqual([`/api${cmpKey(RUN_BASE, RUN_CAND)}`]);
  });

  it("the suite filter is a convenience that can be removed", async () => {
    standard();
    renderApp(page(RUN_BASE));
    await screen.findByText(/Showing runs of suite/);
    fireEvent.click(screen.getByRole("button", { name: "Show every suite" }));
    expect(await screen.findByText(RUN_OTHER)).toBeTruthy();
    expect(screen.getByText("Showing runs of every suite.")).toBeTruthy();
  });

  it("swaps baseline and candidate, and Back and Forward step through the pairs", async () => {
    const { calls } = standard();
    renderApp(page(RUN_BASE, RUN_CAND));
    await screen.findByText("No observed regression in 1 case");
    fireEvent.click(screen.getByRole("button", { name: "Swap baseline and candidate" }));
    expect(location()).toBe(page(RUN_CAND, RUN_BASE));
    await screen.findByText("No observed regression in 1 case");
    expect(compareCalls(calls)).toEqual([`/api${cmpKey(RUN_BASE, RUN_CAND)}`, `/api${cmpKey(RUN_CAND, RUN_BASE)}`]);
    fireEvent.click(screen.getByRole("button", { name: "test-back" }));
    expect(location()).toBe(page(RUN_BASE, RUN_CAND));
    expect(within(document.querySelector("[data-slot=baseline]") as HTMLElement).getByText(RUN_BASE)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "test-forward" }));
    expect(location()).toBe(page(RUN_CAND, RUN_BASE));
  });

  it("clears one side without touching the other", async () => {
    standard();
    renderApp(page(RUN_BASE, RUN_CAND));
    await screen.findByText("No observed regression in 1 case");
    fireEvent.click(screen.getByRole("button", { name: "Clear the baseline" }));
    expect(location()).toBe(page(undefined, RUN_CAND));
  });

  it("accepts a typed run id, and refuses text that is not one", async () => {
    standard();
    renderApp("/comparisons");
    await screen.findByText(RUN_OTHER);
    const input = screen.getByRole("textbox", { name: "Or enter a run id" });
    fireEvent.change(input, { target: { value: "not-a-run" } });
    fireEvent.click(screen.getByRole("button", { name: "Use as candidate" }));
    expect(screen.getByRole("alert").textContent).toMatch(/Not a run id/);
    expect(location()).toBe("/comparisons");
    fireEvent.change(input, { target: { value: ` ${RUN_CAND} ` } });
    fireEvent.click(screen.getByRole("button", { name: "Use as candidate" }));
    expect(location()).toBe(page(undefined, RUN_CAND));
  });

  it("ignores and names invalid ids in the address, sending no request for them", async () => {
    const { calls } = standard();
    renderApp(`/comparisons?baseline=%3Cimg%20src%3Dx%3E&candidate=${RUN_CAND}`);
    expect(await screen.findByText(/The baseline in the address was not a valid run id and was ignored/)).toBeTruthy();
    await screen.findByText((_, el) => el?.tagName === "P" && el.textContent === "Showing 1–2 of 2"); // the list, narrowed to the candidate's suite
    expect(calls.map((c) => c.url).some((u) => u.includes("img"))).toBe(false);
    expect(compareCalls(calls)).toEqual([]);
  });

  it("never compares a run with itself", async () => {
    const { calls } = standard();
    renderApp(page(RUN_BASE, RUN_BASE));
    expect(await screen.findByText("A run cannot be compared with itself")).toBeTruthy();
    expect(compareCalls(calls)).toEqual([]);
  });

  it("says when a chosen run does not exist", async () => {
    standard({ [`/runs/${RUN_OTHER}`]: json({ detail: "run not found" }, 404), [cmpKey(RUN_OTHER, RUN_CAND)]: json({ detail: "baseline run not found" }, 404) });
    renderApp(page(RUN_OTHER, RUN_CAND));
    expect(await screen.findByText("No stored run has this id.")).toBeTruthy();
    expect(await screen.findByText("baseline run not found")).toBeTruthy();
  });

  it("links from run details to the comparison, as either side", async () => {
    standard();
    renderApp(`/runs/${RUN_BASE}`);
    const baseline = await screen.findByRole("link", { name: "as the baseline" });
    expect(baseline.getAttribute("href")).toBe(page(RUN_BASE));
    expect(screen.getByRole("link", { name: "as the candidate" }).getAttribute("href")).toBe(page(undefined, RUN_BASE));
  });
});

describe("the API decides comparability", () => {
  it("shows the engine's refusal of an incompatible pair, and no result", async () => {
    standard({ [cmpKey(RUN_BASE, RUN_CAND)]: json({ detail: "not comparable: the runs used different suites or cases" }, 422) });
    renderApp(page(RUN_BASE, RUN_CAND));
    const alert = await screen.findByText("These runs cannot be compared");
    expect(alert.closest("[data-state='not-comparable']")!.textContent).toContain("the runs used different suites or cases");
    expect(screen.queryByText(/observed regression/i)).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("treats a validation error as an error, not as an incompatible pair", async () => {
    standard({ [cmpKey(RUN_BASE, RUN_CAND)]: json({ detail: [{ msg: "bad" }] }, 422) });
    renderApp(page(RUN_BASE, RUN_CAND));
    expect(await screen.findByText("Request failed")).toBeTruthy();
    expect(screen.queryByText("These runs cannot be compared")).toBeNull();
  });

  it("shows loading, then an API failure with Retry", async () => {
    let fail = true;
    standard({ [cmpKey(RUN_BASE, RUN_CAND)]: () => (fail ? json({ detail: "database unavailable" }, 503) : json(makeComparison())) });
    renderApp(page(RUN_BASE, RUN_CAND));
    expect(screen.getByText("Comparing runs")).toBeTruthy();
    expect(await screen.findByText("Database unavailable")).toBeTruthy();
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("No observed regression in 1 case")).toBeTruthy();
  });

  it("refuses a malformed comparison instead of showing gaps", async () => {
    standard({ [cmpKey(RUN_BASE, RUN_CAND)]: json({ comparison: { cases: "nope" } }) });
    renderApp(page(RUN_BASE, RUN_CAND));
    expect(await screen.findByText("Unexpected response")).toBeTruthy();
  });

  it("a late answer for a pair the user has left is never shown", async () => {
    let release: (r: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => (release = resolve));
    standard({
      [cmpKey(RUN_BASE, RUN_CAND)]: () => pending,
      [`/runs/${RUN_OTHER}/cases`]: json(cases(RUN_OTHER, 31)),
      [cmpKey(RUN_BASE, RUN_OTHER)]: json(makeComparison({ suite_id: "fresh-suite", b: makeSide({ label: "candidate", run_id: RUN_OTHER }) })),
    });
    renderApp(page(RUN_BASE, RUN_CAND));
    await screen.findByText("Comparing runs");
    fireEvent.click(screen.getByRole("button", { name: "Choose different runs" }));
    fireEvent.click(await screen.findByRole("button", { name: "Show every suite" }));
    fireEvent.click(await screen.findByRole("button", { name: `Use ${RUN_OTHER} as candidate` }));
    expect(await screen.findByText(/fresh-suite/)).toBeTruthy();
    await act(async () => {
      release(json(makeComparison({ suite_id: "stale-suite" })));
      await pending;
    });
    expect(screen.queryByText(/stale-suite/)).toBeNull();
    expect(screen.getByText(/fresh-suite/)).toBeTruthy();
  });
});

const labelled = makeComparison(
  {
    regression_observed: true,
    a: makeSide({ critical_violations: 0, outcomes: { passed: 6, failed: 1, inconclusive: 1, errored: 0 }, trials: 8 }),
    b: makeSide({ label: "candidate", run_id: RUN_CAND, verdict: "FAIL", critical_violations: 1, outcomes: { passed: 5, failed: 2, inconclusive: 0, errored: 1 }, trials: 8 }),
    coverage_notes: ["covers only the claims the judge selected; completeness of claim selection is not verified"],
    // Deliberately not alphabetical and not grouped by label: the engine's order must survive.
    cases: [
      makeCaseDiff("zeta-unchanged"),
      makeCaseDiff("alpha-regression", {
        label: "observed_regression", proven_failures_a: 0, proven_failures_b: 2, critical_a: 0, critical_b: 1,
        outcomes_a: { passed: 2, failed: 0, inconclusive: 0, errored: 0 }, outcomes_b: { passed: 0, failed: 2, inconclusive: 0, errored: 0 },
        assertions: [
          makeAssertionDiff("no-executions", { a: { passed: 2 }, b: { passed: 1, failed: 1 } }),
          makeAssertionDiff("stated-balance", { a: { passed: 2 }, b: { passed: 2 }, vacuous_a: 2, vacuous_b: 1 }),
          makeAssertionDiff("status", { a: { passed: 2 }, b: { failed: 2 } }),
        ],
      }),
      makeCaseDiff("mid-fix", { label: "observed_fix", proven_failures_a: 1, proven_failures_b: 0 }),
      makeCaseDiff("beta-changed", { label: "changed", outcomes_b: { passed: 0, failed: 0, inconclusive: 1, errored: 0 } }),
    ],
  },
  { cost_difference: { known_usd: null, upper_bound_usd: "0.00000176" } },
);

describe("results", () => {
  async function show(view: ComparisonView = labelled) {
    standard({}, view);
    renderApp(page(RUN_BASE, RUN_CAND));
    await screen.findByText(/observed regression in/i);
  }

  it("keeps the caveat first and visible, in plain words and the engine's own", async () => {
    await show();
    const note = screen.getByRole("complementary", { name: "How to read this comparison" });
    expect(note.textContent).toContain("Observed differences are not statistical proof of improvements or regressions.");
    expect(note.textContent).toContain("A judge result counts toward a trial's outcome but never overrides a deterministic safety check");
    expect(note.textContent).toContain("an invalid judge response is an error, not an agent failure");
    expect(note.textContent).not.toMatch(/advisory/i);
    expect(note.textContent).toContain("synthetic engine caveat");
    const summary = screen.getByRole("heading", { name: /Summary/ });
    expect(note.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy(); // before every result
  });

  it("states an observed regression and links to it", async () => {
    await show();
    expect(screen.getByText("Observed regression in 1 of 4 cases").getAttribute("data-regression")).toBe("true");
    const tally = within(screen.getByRole("list", { name: "Cases by label" }));
    expect(tally.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["1 observed regression", "1 observed fix", "1 changed", "1 unchanged"]);
    const link = screen.getByRole("link", { name: "alpha-regression" });
    expect(link.getAttribute("href")).toBe("#case-alpha-regression");
    expect(document.querySelector(link.getAttribute("href")!)).not.toBeNull();
  });

  it("shows every case in the engine's order with its label, and opens only cases with a difference", async () => {
    await show();
    const rows = [...document.querySelectorAll<HTMLDetailsElement>("details[data-label]")];
    expect(rows.map((r) => r.id)).toEqual(["case-zeta-unchanged", "case-alpha-regression", "case-mid-fix", "case-beta-changed"]);
    expect(rows.map((r) => r.dataset.label)).toEqual(["unchanged", "observed_regression", "observed_fix", "changed"]);
    expect(rows.map((r) => r.open)).toEqual([false, true, true, true]);
    expect(within(rows[1]!).getByText("observed regression").getAttribute("data-result")).toBe("fail");
    expect(within(rows[2]!).getByText("observed fix").getAttribute("data-result")).toBe("pass");
    expect(within(rows[3]!).getByText("changed").getAttribute("data-result")).toBe("inconclusive");
    expect(within(rows[0]!).getByText("unchanged").getAttribute("data-result")).toBe("neutral");
  });

  it("shows proven failures and critical violations per case, and critical violations per run", async () => {
    await show();
    const regression = document.getElementById("case-alpha-regression")!;
    expect(regression.querySelector("[data-proven]")!.textContent).toBe("Proven failures 0 → 2");
    expect(regression.querySelector("[data-critical]")!.textContent).toBe("Critical 0 → 1");
    const critical = screen.getByText(/^Critical violations/).closest("tr")!;
    expect(critical.getAttribute("data-differs")).toBe("true");
    expect(within(critical).getAllByRole("cell").map((c) => c.textContent)).toEqual(["0", "1"]);
  });

  it("shows each assertion's counts exactly as sent, in the engine's order, marking those that differ", async () => {
    await show();
    const table = document.getElementById("case-alpha-regression")!.querySelector("table")!;
    const rows = [...table.querySelectorAll("tbody tr")];
    expect(rows.map((r) => r.getAttribute("data-assertion"))).toEqual(["no-executions", "stated-balance", "status"]);
    expect(rows.map((r) => r.getAttribute("data-differs"))).toEqual(["true", "false", "true"]);
    const cells = rows.map((r) => [...r.querySelectorAll("td")].map((td) => td.textContent));
    expect(cells[0]).toEqual(["passed 2", "passed 1 · failed 1"]);
    expect(cells[2]).toEqual(["passed 2", "failed 2"]);
    expect(within(table).getByText(/Assertion outcomes \(3, 2 differ\)/)).toBeTruthy();
  });

  it("separates vacuous passes from verified ones, on the assertion and on the case", async () => {
    await show();
    const row = document.querySelector("tr[data-assertion='stated-balance']")!;
    const [a, b] = [...row.querySelectorAll("td")];
    expect(a!.textContent).toBe("passed 2(2 vacuous: no checkable statement)");
    expect(b!.textContent).toBe("passed 2(1 vacuous: no checkable statement)");
    expect(document.getElementById("case-alpha-regression")!.querySelector("[data-vacuous-case]")!.textContent).toBe("Vacuous passes 2 → 1");
    expect(document.getElementById("case-zeta-unchanged")!.querySelector("[data-vacuous-case]")).toBeNull();
  });

  it("shows run identity, verdicts and outcome counts side by side, marking rows that differ", async () => {
    await show();
    const verdict = screen.getByText(/^Verdict/, { selector: "th" }).closest("tr")!;
    expect(verdict.getAttribute("data-differs")).toBe("true");
    const errored = screen.getByText(/^Trials errored/, { selector: "th" }).closest("tr")!;
    expect(within(errored).getAllByRole("cell").map((c) => c.textContent)).toEqual(["0", "1"]);
    const recorded = screen.getByText(/^Trials recorded/, { selector: "th" }).closest("tr")!;
    expect(recorded.getAttribute("data-differs")).toBe("false");
    const sides = screen.getByRole("table", { name: "Baseline and candidate runs side by side" });
    expect(within(sides).getByRole("link", { name: RUN_CAND }).getAttribute("href")).toBe(`/runs/${RUN_CAND}`);
  });

  it("links each case to the trials of each run, without pairing them", async () => {
    await show(makeComparison());
    const caseRow = document.getElementById("case-case-a")!;
    caseRow.setAttribute("open", "");
    const baseline = await within(caseRow).findByRole("link", { name: "Baseline trial 11, attempt 0, failed" });
    expect(baseline.getAttribute("href")).toBe("/trials/11");
    expect(within(caseRow).getByRole("link", { name: "Candidate trial 21, attempt 0, passed" }).getAttribute("href")).toBe("/trials/21");
  });

  it("still shows the comparison when the trial lists cannot be loaded", async () => {
    standard({ [`/runs/${RUN_CAND}/cases`]: json({ detail: "database unavailable" }, 503) });
    renderApp(page(RUN_BASE, RUN_CAND));
    await screen.findByText("No observed regression in 1 case");
    expect(screen.getAllByText("not available").length).toBe(2);
  });

  it("shows the groundedness judge's coverage note only when the engine sends one", async () => {
    await show();
    const note = screen.getByRole("complementary", { name: "Groundedness judge coverage" });
    expect(note.textContent).toContain("The judge result covers only the claims the judge selected; completeness of claim selection is not verified.");
    cleanup();
    await show(makeComparison());
    expect(screen.queryByRole("complementary", { name: "Groundedness judge coverage" })).toBeNull();
  });
});

describe("costs", () => {
  async function costs(view: ComparisonView) {
    standard({}, view);
    renderApp(page(RUN_BASE, RUN_CAND));
    await screen.findByText(/observed regression in/i);
    return screen.getByText("Recorded cost").closest("tr")!;
  }

  it("shows exact totals and the exact difference as the API's strings", async () => {
    const row = await costs(
      makeComparison(
        { a: makeSide({ cost: { known_usd: "0.0075678", upper_bound_usd: "0.0075678", complete: true, parts: ["agent"] } }), b: makeSide({ label: "candidate", run_id: RUN_CAND, cost: { known_usd: "0.0085115", upper_bound_usd: "0.0085115", complete: true, parts: ["agent"] } }) },
        { cost_difference: { known_usd: "0.0009437", upper_bound_usd: "0.0009437" } },
      ),
    );
    expect([...row.querySelectorAll("[data-cost-kind]")].map((e) => [e.textContent, e.getAttribute("data-cost-kind")])).toEqual([["$0.0075678", "exact"], ["$0.0085115", "exact"]]);
    expect(screen.getByText("+$0.0009437").getAttribute("data-exact-difference")).toBe("true");
    expect(screen.queryByText("Difference of the upper bounds")).toBeNull();
  });

  it("never shows an upper bound as spending, and labels the bounds difference for what it is", async () => {
    const row = await costs(
      makeComparison(
        {
          a: makeSide({ cost: { known_usd: "0.0011926", upper_bound_usd: "0.00142212", complete: false, parts: ["agent", "judge", "embeddings"] } }),
          b: makeSide({ label: "candidate", run_id: RUN_CAND, cost: { known_usd: "0.0012499", upper_bound_usd: "0.00125166", complete: false, parts: ["agent", "judge", "embeddings"] } }),
        },
        { cost_difference: { known_usd: null, upper_bound_usd: "-0.00017046" } },
      ),
    );
    expect(within(row).getByText("at least $0.0011926, at most $0.00142212")).toBeTruthy();
    expect(within(row).getAllByText(/not measured spending/).length).toBe(2);
    expect(screen.getByText("unknown: at least one total is not exact").getAttribute("data-exact-difference")).toBe("false");
    expect(screen.getByText("−$0.00017046")).toBeTruthy();
    expect(screen.getByText(/It compares two bounds: it is not spending, and not a bound on the actual difference/)).toBeTruthy();
    expect(screen.getAllByText("agent + judge + embeddings")).toHaveLength(2);
  });

  it("keeps an unknown cost unknown", async () => {
    await costs(makeComparison({ b: makeSide({ label: "candidate", run_id: RUN_CAND, cost: null }) }, { cost_difference: { known_usd: null, upper_bound_usd: null } }));
    expect(screen.getByText("no cost record").getAttribute("data-cost-kind")).toBe("unknown");
    expect(screen.getByText("unknown: a run has no cost record")).toBeTruthy();
    expect(screen.queryByText("$0")).toBeNull(); // unknown is never shown as zero
  });

  it("keeps digits beyond floating-point precision", async () => {
    await costs(makeComparison({}, { cost_difference: { known_usd: "0.000000000000000001", upper_bound_usd: "0.000000000000000001" } }));
    expect(screen.getByText("+$0.000000000000000001")).toBeTruthy();
  });
});

describe("accessibility", () => {
  it("names every control and table, and marks the current choices", async () => {
    standard();
    renderApp(page(RUN_BASE));
    await screen.findByRole("list", { name: /Stored runs, newest first/ });
    expect(screen.getByRole("region", { name: "Baseline" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "Candidate" })).toBeTruthy();
    expect(screen.getByRole("list", { name: /Stored runs, newest first/ })).toBeTruthy();
    for (const button of screen.getAllByRole("button")) expect(button.textContent!.trim() || button.getAttribute("aria-label")).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Or enter a run id" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: `Use ${RUN_CAND} as candidate` }));
    await screen.findByText("No observed regression in 1 case");
    expect(screen.getByRole("table", { name: "Baseline and candidate runs side by side" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Choose different runs" }).getAttribute("aria-expanded")).toBe("false");
  });
});
