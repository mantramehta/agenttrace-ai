import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { buildUrl } from "../api/client";
import { resetTelemetry } from "../api/telemetry";
import { GATE_DOCS_URL, GATE_EXAMPLE_URL } from "../links";
import { OVERVIEW_RUN_LIMIT } from "../overview";
import {
  makeAssertion,
  makeCase,
  makeComparison,
  makePage,
  makeRun,
  makeRunDetail,
  makeTrial,
  makeTrialDetail,
  makeVersions,
  runsKey,
} from "../test/fixtures";
import { renderApp } from "../test/harness";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const BASE = "run-20261214t120914z-38028e82";
const CAND = "run-20261217t025934z-a510c6f8";
const BASE_TRIAL = 45;
const CAND_TRIAL = 46;
const OVERVIEW_RUNS = buildUrl("/runs", { sort: "-started_at", limit: OVERVIEW_RUN_LIMIT }).replace(/^\/api/, "");

const baseline = makeRun({
  run_id: BASE, suite_id: "shopdesk-rag", verdict: "PASS", started_at: "2026-12-14T12:09:00Z",
  trials: { planned: 1, recorded: 1, passed: 1, failed: 0, inconclusive: 0, errored: 0 },
}); // fmt: skip
const candidate = makeRun({
  run_id: CAND, suite_id: "shopdesk-rag", verdict: "INCONCLUSIVE", started_at: "2026-12-17T02:59:00Z",
  trials: { planned: 1, recorded: 1, passed: 0, failed: 0, inconclusive: 0, errored: 1 },
}); // fmt: skip

const checks = (judge: string) => [
  ...Array.from({ length: 14 }, (_, i) => makeAssertion(i, { critical: i < 3 })),
  makeAssertion(14, { assertion_id: "groundedness", kind: "groundedness_judge", outcome: judge }),
];

/** Everything the Overview, and each page its cards open, may ask for. */
function handlers(health: Record<string, unknown> = { ...HEALTH_OK, public: true }): Record<string, ReturnType<typeof json> | Response | Error> {
  const trial = (id: number, runId: string, outcome: string) => ({
    [`/trials/${id}`]: json(makeTrialDetail({ trial_id: id, run_id: runId, outcome })),
    [`/trials/${id}/assertions`]: json({ trial_id: id, trial_outcome: outcome, assertions: checks(id === CAND_TRIAL ? "error" : "passed") }),
    [`/trials/${id}/judge`]: json({ trial_id: id, trial_outcome: outcome, note: "synthetic judge note", results: [] }),
    [`/trials/${id}/trace`]: json({ trial_id: id, agent: null, judge: null }),
  });
  const detail = (run: typeof baseline, id: number) => json(makeRunDetail({ run_id: run.run_id, trial_list: [makeTrial({ trial_id: id })] }));
  return {
    "/health": json(health),
    "/versions?limit=100": json(makeVersions()),
    [runsKey()]: json(makePage([candidate, baseline])),
    [OVERVIEW_RUNS]: json(makePage([candidate, baseline])),
    [`/runs/${BASE}`]: detail(baseline, BASE_TRIAL),
    [`/runs/${CAND}`]: detail(candidate, CAND_TRIAL),
    [`/runs/${BASE}/cases`]: json({ run_id: BASE, trials_per_case: 1, cases: [makeCase({ recorded: 1, passed: 1, trials: [makeTrial({ trial_id: BASE_TRIAL })] })] }),
    [`/runs/${CAND}/cases`]: json({ run_id: CAND, trials_per_case: 1, cases: [makeCase({ recorded: 1, errored: 1, trials: [makeTrial({ trial_id: CAND_TRIAL })] })] }),
    ...trial(BASE_TRIAL, BASE, "passed"),
    ...trial(CAND_TRIAL, CAND, "errored"),
    [`/comparisons?baseline=${BASE}&candidate=${CAND}`]: json(makeComparison({}, { baseline_run_id: BASE, candidate_run_id: CAND })),
  };
}

const h1 = (name: string | RegExp) => screen.findByRole("heading", { level: 1, name });
const cards = () => within(screen.getByRole("region", { name: "Explore the demo" })).getAllByRole("link");
const evidence = () => screen.getByRole("region", { name: "Demo evidence" });

describe("the Overview at /", () => {
  it("is the home page: / shows it, with no redirect", async () => {
    fakeApi(handlers());
    renderApp("/");
    expect(await h1("AgentTrace")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/");
    expect(screen.getByText("Evaluate AI-agent behavior, inspect execution evidence, and detect regressions before deployment.")).toBeTruthy();
    expect(screen.getByText("00 / Overview")).toBeTruthy();
  });

  it("is in the sidebar, marked current only on /, and the brand link goes home", async () => {
    fakeApi(handlers());
    renderApp("/");
    await h1("AgentTrace");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: /Overview/ }).getAttribute("aria-current")).toBe("page");
    expect(within(nav).getByRole("link", { name: "Runs" }).getAttribute("aria-current")).toBeNull();
    expect(within(screen.getByRole("banner")).getAllByRole("link")[0]!.getAttribute("href")).toBe("/");
    fireEvent.click(within(nav).getByRole("link", { name: /Runs/ }));
    await h1("Runs");
    expect(within(nav).getByRole("link", { name: /Overview/ }).getAttribute("aria-current")).toBeNull();
  });
});

describe("public demo wording", () => {
  it("says public, read-only and fictional when the API reports public mode", async () => {
    fakeApi(handlers());
    renderApp("/");
    const notice = await screen.findByRole("complementary", { name: "About this demo" });
    await waitFor(() => expect(notice.textContent).toContain("Public read-only demo · fictional ShopDesk data"));
    expect(notice.textContent).toContain("Nothing on this site runs an agent, calls a provider or changes data");
  });

  it("does not claim to be a public demo on a local dashboard", async () => {
    fakeApi(handlers({ ...HEALTH_OK, public: false }));
    renderApp("/");
    const notice = await screen.findByRole("complementary", { name: "About this demo" });
    await waitFor(() => expect(notice.textContent).toContain("Read-only dashboard"));
    expect(notice.textContent).not.toMatch(/Public|fictional/);
  });
});

describe("the four navigation cards", () => {
  it("are all real links, with destinations taken from the real data", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    const links = cards();
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      "/runs",
      `/trials/${BASE_TRIAL}`, // the PASS baseline's trial, preferred over the newer INCONCLUSIVE run
      `/comparisons?baseline=${BASE}&candidate=${CAND}`,
      "#github",
    ]);
    expect(links.map((l) => within(l).getByRole("heading", { level: 3 }).textContent)).toEqual([
      "Evaluation Runs", "Trace Inspector", "Version Comparisons", "CI Regression Gate",
    ]); // fmt: skip
    for (const link of links) {
      link.focus();
      expect(document.activeElement).toBe(link); // keyboard reachable
    }
  });

  it("each destination works", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    fireEvent.click(cards()[0]!);
    expect(await h1("Runs")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/runs");

    fireEvent.click(within(screen.getByRole("navigation", { name: "Main" })).getByRole("link", { name: /Overview/ }));
    await screen.findByText(BASE);
    fireEvent.click(cards()[1]!);
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe(`/trials/${BASE_TRIAL}`));
    expect(await screen.findByRole("heading", { level: 1 })).toBeTruthy();

    fireEvent.click(within(screen.getByRole("navigation", { name: "Main" })).getByRole("link", { name: /Overview/ }));
    await screen.findByText(BASE);
    fireEvent.click(cards()[2]!);
    expect(await h1("Comparisons")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe(`/comparisons?baseline=${BASE}&candidate=${CAND}`);
  });

  it("Trace Inspector falls back to another readable trial when no run passed", async () => {
    fakeApi({
      ...handlers(),
      [OVERVIEW_RUNS]: json(makePage([candidate])),
    });
    renderApp("/");
    await screen.findByText(CAND);
    expect(cards()[1]!.getAttribute("href")).toBe(`/trials/${CAND_TRIAL}`);
  });

  it("Trace Inspector falls back to the runs list when no trial can be read", async () => {
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: json(makePage([])) });
    renderApp("/");
    await screen.findByRole("heading", { level: 2, name: "Explore the demo" });
    expect(cards()[1]!.getAttribute("href")).toBe("/runs");
  });

  it("the gate card points at an element that exists on the page", async () => {
    fakeApi(handlers());
    renderApp("/");
    await h1("AgentTrace");
    const target = cards()[3]!.getAttribute("href")!.slice(1);
    expect(document.getElementById(target)?.textContent).toContain("GitHub demonstration");
  });

  it("every card still has a working destination while loading, when the API is down, and with no data", async () => {
    const never = () => new Promise<Response>(() => undefined);
    for (const answers of [
      { ...handlers(), [OVERVIEW_RUNS]: never },
      { ...handlers(), [OVERVIEW_RUNS]: new Response("", { status: 503 }) },
      { ...handlers(), [OVERVIEW_RUNS]: json(makePage([])) },
    ]) {
      fakeApi(answers);
      renderApp("/");
      await h1("AgentTrace");
      expect(cards().map((l) => l.getAttribute("href"))).toEqual(["/runs", "/runs", "/comparisons", "#github"]);
      cleanup();
    }
  });

  it("a single run offers no invented comparison", async () => {
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: json(makePage([baseline])) });
    renderApp("/");
    await screen.findByText(BASE);
    expect(cards()[2]!.getAttribute("href")).toBe("/comparisons");
    expect(cards()[2]!.textContent).toContain("Choose two runs");
  });
});

describe("the demo evidence", () => {
  it("shows the PASS baseline and the INCONCLUSIVE candidate from the API, newest first", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    const panel = evidence();
    const rows = within(panel).getAllByRole("listitem").filter((li) => li.querySelector("a.mono"));
    expect(rows.map((r) => r.querySelector("a.mono")!.textContent)).toEqual([CAND, BASE]);
    expect(within(panel).getByLabelText("Runs by verdict").textContent).toMatch(/1 INCONCLUSIVE.*1 PASS|1 PASS.*1 INCONCLUSIVE/);
    expect(within(rows[0]!).getByText("INCONCLUSIVE")).toBeTruthy();
    expect(within(rows[1]!).getByText("PASS")).toBeTruthy();
    expect(rows[0]!.querySelector("a.mono")!.getAttribute("href")).toBe(`/runs/${CAND}`);
  });

  it("explains the INCONCLUSIVE candidate accurately: checks passed, the judge errored, no agent failure", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(CAND);
    await waitFor(() => expect(evidence().textContent).toContain("14 of 14 deterministic checks passed (3 of 3 critical)"));
    const row = screen.getByText(CAND).closest("li")!;
    expect(row.textContent).toContain("Not a pass, and no agent failure was proven");
    expect(row.textContent).toContain("the groundedness judge recorded an ERROR (an evaluator problem)");
    expect(row.textContent).toContain("0 critical violations");
    expect(row.textContent).not.toMatch(/misbehav|business-rule failure|regression|FAIL/);
    const pass = screen.getByText(BASE).closest("li")!;
    expect(pass.textContent).toContain("Every planned trial ran and passed its checks.");
    expect(within(pass).getByRole("link", { name: "Open its trial and trace" }).getAttribute("href")).toBe(`/trials/${BASE_TRIAL}`);
  });

  it("states that the runs are smoke tests and invents no metric", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    expect(evidence().textContent).toContain("Each demo run is a smoke test: one case, one trial");
    expect(evidence().textContent).toContain("not statistical evidence");
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/%|customers|users|per second|faster|accuracy|success rate|uptime|\d+x\b/i);
    expect(text).not.toMatch(/reliab(le|ility) (of|is) \d/i);
  });

  it("shows how many runs there are when more exist than were read", async () => {
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: json(makePage([candidate, baseline], 250)) });
    renderApp("/");
    await screen.findByText(BASE);
    expect(evidence().textContent).toContain("250 runs");
    expect(evidence().textContent).toContain("Showing the newest 2 of 250 runs.");
    expect(within(evidence()).getByRole("link", { name: "See all runs" }).getAttribute("href")).toBe("/runs");
  });

  it("a run whose details cannot be read is still listed, with only what the summary says", async () => {
    fakeApi({ ...handlers(), [`/runs/${CAND}`]: new Response("", { status: 500 }) });
    renderApp("/");
    await screen.findByText(CAND);
    await waitFor(() => expect(screen.getByText(BASE).closest("li")!.textContent).toContain("14 of 14"));
    const row = screen.getByText(CAND).closest("li")!;
    expect(row.textContent).toContain("no agent failure was proven");
    expect(row.textContent).not.toContain("deterministic checks");
    expect(within(row).queryByRole("link", { name: "Open its trial and trace" })).toBeNull();
  });
});

describe("loading, empty and unavailable states", () => {
  it("shows a loading state in the evidence panel while the page chrome is already there", async () => {
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: () => new Promise<Response>(() => undefined) });
    renderApp("/");
    expect(await within(evidence()).findByRole("status")).toBeTruthy();
    expect(within(evidence()).getByText("Loading the demo runs")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: "AgentTrace" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "How it works" })).toBeTruthy();
  });

  it("shows an empty state when there are no runs", async () => {
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: json(makePage([])) });
    renderApp("/");
    expect(await within(evidence()).findByText("No runs are available yet")).toBeTruthy();
    expect(within(evidence()).queryByText(/smoke test/)).toBeNull();
  });

  it("shows the API's error with a working Retry when the runs cannot be read", async () => {
    let healthy = false;
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: () => Promise.resolve(healthy ? json(makePage([baseline])) : new Response("", { status: 503 })) });
    renderApp("/");
    const alert = await within(evidence()).findByRole("alert");
    expect(alert.textContent).toMatch(/ERR_/); // the shared error state, with its code
    expect(within(alert).getByRole("button", { name: "Retry" })).toBeTruthy();
    healthy = true;
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(BASE)).toBeTruthy();
    expect(within(evidence()).queryByRole("alert")).toBeNull();
  });

  it("an unreachable API gives a deployment-neutral hint, not only local instructions", async () => {
    fakeApi({ ...handlers(), [OVERVIEW_RUNS]: new Error("network down") });
    renderApp("/");
    const alert = await within(evidence()).findByRole("alert");
    expect(alert.textContent).toContain("The API is not answering. Try again in a moment.");
    expect(alert.textContent).toContain("If you run AgentTrace locally");
  });
});

describe("how it works and the GitHub demonstration", () => {
  it("lists the five steps in order and says the dashboard is read-only", async () => {
    fakeApi(handlers());
    renderApp("/");
    const panel = await screen.findByRole("region", { name: "How it works" });
    const steps = within(within(panel).getByRole("list")).getAllByRole("listitem");
    expect(steps.map((s) => within(s).getByRole("heading", { level: 3 }).textContent)).toEqual([
      "Agent execution", "Evidence capture", "Evaluation", "Regression comparison", "CI decision",
    ]); // fmt: skip
    expect(panel.textContent).toContain("The command-line tools and your CI integration perform these steps.");
    expect(panel.textContent).toContain("cannot run an agent, call a provider or change data");
    expect(panel.textContent).toContain("never overrides them"); // the judge is non-critical
  });

  it("labels draft PR #2 as a historical example whose INCONCLUSIVE result is fail-closed, not a regression", async () => {
    fakeApi(handlers());
    renderApp("/");
    const panel = await screen.findByRole("region", { name: "GitHub demonstration" });
    expect(panel.textContent).toContain("historical example");
    expect(panel.textContent).toContain("Observed result: INCONCLUSIVE (exit 2), fail-closed.");
    expect(panel.textContent).toContain("not a demonstrated business-rule regression");
    expect(panel.textContent).toContain("red by design");
    expect(panel.textContent).toContain("The pull request was never merged");
    expect(panel.textContent).not.toMatch(/regression (was )?detected|regressed/i);
  });

  it("links to the pull request and the docs safely", async () => {
    fakeApi(handlers());
    renderApp("/");
    const panel = await screen.findByRole("region", { name: "GitHub demonstration" });
    const pr = within(panel).getByRole("link", { name: /View draft pull request #2/ });
    expect(pr.getAttribute("href")).toBe("https://github.com/mantramehta/agenttrace-ai/pull/2");
    expect(GATE_EXAMPLE_URL).toBe(pr.getAttribute("href"));
    const docs = within(panel).getByRole("link", { name: /How the gate works/ });
    expect(docs.getAttribute("href")).toBe(GATE_DOCS_URL);
    for (const link of [pr, docs]) {
      expect(link.getAttribute("target")).toBe("_blank");
      expect(link.getAttribute("rel")).toBe("noopener noreferrer");
      expect(link.textContent).toContain("opens GitHub in a new tab");
    }
  });
});

describe("themes and responsive layout", () => {
  const html = () => screen.getByRole("main").innerHTML;

  it("uses only the design tokens, so it follows Light, Dark and System", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    const markup = html();
    expect(markup).not.toMatch(/style=|#[0-9a-fA-F]{3,6}\b|rgb\(|bg-white|bg-black|text-white|text-black|-\[#/);
    for (const theme of ["dark", "light"]) {
      document.documentElement.setAttribute("data-theme", theme);
      expect(screen.getByRole("heading", { level: 1, name: "AgentTrace" })).toBeTruthy(); // renders under either
    }
    document.documentElement.removeAttribute("data-theme");
  });

  it("is built to reflow: cards 1, 2 or 4 across; the flow stacks until wide; long ids wrap; nothing is fixed-width", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    const grid = screen.getByRole("region", { name: "Explore the demo" }).querySelector("ul")!;
    expect(grid.className).toContain("sm:grid-cols-2");
    expect(grid.className).toContain("xl:grid-cols-4");
    expect(grid.className).not.toMatch(/(^|\s)grid-cols-[2-9]/); // one column on a phone
    const flow = within(screen.getByRole("region", { name: "How it works" })).getByRole("list");
    expect(flow.className).toContain("xl:grid-cols-5");
    expect(flow.className).not.toMatch(/(^|\s)grid-cols-[2-9]/);
    for (const id of [CAND, BASE]) expect(screen.getByText(id).className).toContain("break-all");
    expect(html()).not.toMatch(/(^|[\s"])(w|min-w)-\[\d+(px|rem)\]/); // no fixed widths that could overflow a phone
  });

  it("keeps a sensible reading order for keyboard and screen-reader users", async () => {
    fakeApi(handlers());
    renderApp("/");
    await screen.findByText(BASE);
    const order = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(order).toEqual(["Explore the demo", "Demo evidence", "How it works", "GitHub demonstration"]);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });
});
