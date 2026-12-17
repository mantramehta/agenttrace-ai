import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetTelemetry } from "../api/telemetry";
import { NO_FILTERS } from "../runsQuery";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import { makePage, makeRun, makeVersions, runsKey, SHA_A } from "../test/fixtures";
import { renderApp } from "../test/harness";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

const VERSIONS = "/versions?limit=100";
const where = () => screen.getByTestId("location").textContent;
const filtered = (patch: Partial<typeof NO_FILTERS>) => ({ filters: { ...NO_FILTERS, ...patch } });
const runCalls = (calls: { url: string }[]) => calls.map((c) => c.url).filter((u) => u.startsWith("/api/runs?"));

const PASS = makeRun({ run_id: "run-20261201t100000z-aaaa0001" });
const FAIL = makeRun({
  run_id: "run-20261202t100000z-aaaa0002",
  started_at: "2026-12-02T10:00:00Z",
  finished_at: "2026-12-02T10:00:30Z",
  verdict: "FAIL",
  trials: { planned: 3, recorded: 3, passed: 1, failed: 1, inconclusive: 1, errored: 0 },
  critical_violations: 2,
  version: { config_sha256: SHA_A, version: "vx", model: "m", effort: null },
  cost: {
    agent_known_usd: "0.0000600", agent_upper_bound_usd: "0.0200600", agent_complete: false,
    judge_known_usd: "0.0000280", judge_upper_bound_usd: "0.0000280", judge_complete: true,
    embedding_upper_bound_usd: "0.00000500",
  },
});

describe("the runs table", () => {
  it("shows every field of each run as the API returned it", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()), [runsKey()]: json(makePage([FAIL, PASS])) });
    renderApp("/runs");
    const row = (await screen.findByText(FAIL.run_id)).closest("tr")!;
    expect(row.getAttribute("data-verdict")).toBe("FAIL");
    expect(within(row).getByText("FAIL").getAttribute("data-result")).toBe("fail");
    expect(within(row).getByRole("link", { name: FAIL.run_id }).getAttribute("href")).toBe(`/runs/${FAIL.run_id}`);
    expect(within(row).getByText("synthetic-suite")).toBeTruthy();
    expect(row.textContent).toContain(`vx ${SHA_A.slice(0, 12)}`); // version name and the short configuration hash
    expect(row.textContent).toContain("2026-12-02 10:00"); // UTC, zone in the column header
    expect(row.textContent).toContain("3 of 3 recorded");
    expect(row.querySelector("[data-critical='true']")?.textContent).toContain("2 critical");
  });

  it("keeps the cost semantics: partial is a range, embeddings an upper bound, exact is exact", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()), [runsKey()]: json(makePage([FAIL, PASS])) });
    renderApp("/runs");
    const failRow = (await screen.findByText(FAIL.run_id)).closest("tr")!;
    expect(failRow.textContent).toContain("at least $0.0000600, at most $0.0200600");
    expect(failRow.textContent).toContain("$0.0000280"); // the judge, complete
    expect(failRow.textContent).toContain("at most $0.00000500"); // embeddings: only a bound
    expect(failRow.textContent).not.toMatch(/\$0\.0000880|\$0\.0000600(?!,)/); // nothing was added or called "spent"
    const passRow = screen.getByText(PASS.run_id).closest("tr")!;
    expect(passRow.textContent).toContain("$0.0000300");
    expect(passRow.textContent).not.toContain("at most");
  });

  it("marks the default sort (newest started first) on its column header", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()), [runsKey()]: json(makePage([PASS])) });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    expect(screen.getByRole("columnheader", { name: /Started/ }).getAttribute("aria-sort")).toBe("descending");
    expect(screen.getByRole("columnheader", { name: /Finished/ }).getAttribute("aria-sort")).toBe("none");
  });
});

describe("filters, sorting and paging live in the URL", () => {
  it("a verdict filter changes the URL and the request together", async () => {
    const { calls } = fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS, FAIL])),
      [runsKey(filtered({ verdict: "FAIL" }))]: json(makePage([FAIL])),
    });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    fireEvent.click(screen.getByRole("button", { name: "FAIL" }));
    await waitFor(() => expect(screen.queryByText(PASS.run_id)).toBeNull());
    expect(screen.getByText(FAIL.run_id)).toBeTruthy();
    expect(where()).toBe("/runs?verdict=FAIL");
    expect(screen.getByRole("button", { name: "FAIL" }).getAttribute("aria-pressed")).toBe("true");
    expect(runCalls(calls).at(-1)).toBe(`/api${runsKey(filtered({ verdict: "FAIL" }))}`);
  });

  it("changing a filter on a later page starts again at page 1", async () => {
    const { calls } = fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey({ page: 2 })]: json(makePage([PASS], 45, { offset: 20 })),
      [runsKey(filtered({ verdict: "FAIL" }))]: json(makePage([FAIL], 1)),
    });
    renderApp("/runs?page=2");
    await screen.findByText(PASS.run_id);
    fireEvent.click(screen.getByRole("button", { name: "FAIL" }));
    await screen.findByText(FAIL.run_id);
    expect(where()).toBe("/runs?verdict=FAIL"); // no page parameter
    expect(runCalls(calls).at(-1)).toContain("offset=0");
  });

  it("changing the page size and the sort also start again at page 1", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey({ page: 3 })]: json(makePage([PASS], 100, { offset: 40 })),
      [runsKey({ size: 50 })]: json(makePage([PASS], 100, { limit: 50 })),
      [runsKey({ sort: "suite_id" })]: json(makePage([PASS], 100)),
    });
    renderApp("/runs?page=3");
    await screen.findByText(PASS.run_id);
    fireEvent.change(screen.getByLabelText("Rows per page"), { target: { value: "50" } });
    await waitFor(() => expect(where()).toBe("/runs?size=50"));
    cleanup();
    renderApp("/runs?page=3");
    await screen.findByText(PASS.run_id);
    fireEvent.click(screen.getByRole("button", { name: "Suite" }));
    await waitFor(() => expect(where()).toBe("/runs?sort=suite_id"));
  });

  it("Next keeps the filters and moves one page", async () => {
    const { calls } = fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey(filtered({ verdict: "FAIL" }))]: json(makePage([FAIL], 45)),
      [runsKey({ ...filtered({ verdict: "FAIL" }), page: 2 })]: json(makePage([PASS], 45, { offset: 20 })),
    });
    renderApp("/runs?verdict=FAIL");
    await screen.findByText(FAIL.run_id);
    expect(screen.getByRole("button", { name: "Previous" }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("navigation", { name: "Pagination" }).textContent).toContain("Showing 1–20 of 45");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText(PASS.run_id);
    expect(where()).toBe("/runs?verdict=FAIL&page=2");
    expect(runCalls(calls).at(-1)).toContain("verdict=FAIL");
    expect(runCalls(calls).at(-1)).toContain("offset=20");
  });

  it("clicking a column header sorts, and clicking suite twice returns to the default", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS])), [runsKey({ sort: "suite_id" })]: json(makePage([PASS])),
    });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    fireEvent.click(screen.getByRole("button", { name: "Suite" }));
    await waitFor(() => expect(where()).toBe("/runs?sort=suite_id"));
    expect(screen.getByRole("columnheader", { name: /Suite/ }).getAttribute("aria-sort")).toBe("ascending");
    fireEvent.click(screen.getByRole("button", { name: "Suite" }));
    await waitFor(() => expect(where()).toBe("/runs"));
  });

  it("the browser's back and forward buttons walk through the views", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS, FAIL])), [runsKey(filtered({ verdict: "FAIL" }))]: json(makePage([FAIL])),
    });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    fireEvent.click(screen.getByRole("button", { name: "FAIL" }));
    await waitFor(() => expect(screen.queryByText(PASS.run_id)).toBeNull());
    fireEvent.click(screen.getByText("test-back"));
    expect(await screen.findByText(PASS.run_id)).toBeTruthy(); // the unfiltered list is back...
    expect(where()).toBe("/runs");
    expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("true"); // ...and so is the control
    fireEvent.click(screen.getByText("test-forward"));
    await waitFor(() => expect(screen.queryByText(PASS.run_id)).toBeNull());
    expect(where()).toBe("/runs?verdict=FAIL");
  });

  it("a stale response can never overwrite a newer one", async () => {
    let releaseFail!: () => void;
    let releasePass!: () => void;
    const slow = (body: unknown, set: (release: () => void) => void) => () =>
      new Promise<Response>((resolve) => set(() => resolve(json(body))));
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS, FAIL])),
      [runsKey(filtered({ verdict: "FAIL" }))]: slow(makePage([FAIL], 1), (r) => (releaseFail = r)),
      [runsKey(filtered({ verdict: "PASS" }))]: slow(makePage([PASS], 1), (r) => (releasePass = r)),
    });
    renderApp("/runs");
    await screen.findByText(FAIL.run_id);
    fireEvent.click(screen.getByRole("button", { name: "FAIL" })); // request 1 starts...
    fireEvent.click(screen.getByRole("button", { name: "PASS" })); // ...then request 2 replaces it
    await waitFor(() => expect(releasePass).toBeTypeOf("function"));
    releasePass(); // the NEWER request answers first
    await screen.findByText(PASS.run_id);
    releaseFail(); // the OLDER request answers last
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByText(PASS.run_id)).toBeTruthy();
    expect(screen.queryByText(FAIL.run_id)).toBeNull(); // the filter in the URL and the rows still agree
    expect(where()).toBe("/runs?verdict=PASS");
  });
});

describe("what the user types and what the URL carries is validated first", () => {
  it("ignores invalid options in the address, says so, and never sends them", async () => {
    const { calls } = fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey(filtered({ suite: "ok-suite" }))]: json(makePage([PASS])),
    });
    renderApp("/runs?verdict=bogus&page=0&sort=persisted_at&suite=ok-suite");
    await screen.findByText(PASS.run_id);
    const notice = screen.getByText(/were not valid and were ignored/);
    expect(notice.textContent).toContain("verdict, sort, page");
    const sent = runCalls(calls).join(" ");
    expect(sent).toContain("suite_id=ok-suite");
    expect(sent).not.toMatch(/bogus|persisted_at|page/);
  });

  it("explains an invalid suite id and sends nothing; a valid one applies on Enter", async () => {
    const { calls } = fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS])), [runsKey(filtered({ suite: "my-suite" }))]: json(makePage([FAIL], 1)),
    });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    const input = screen.getByLabelText("Suite id") as HTMLInputElement;
    const before = runCalls(calls).length;
    fireEvent.change(input, { target: { value: "Bad Suite!" } });
    fireEvent.submit(input.form!);
    expect((await screen.findByRole("alert")).textContent).toMatch(/Lowercase letters/);
    expect(runCalls(calls)).toHaveLength(before); // nothing was requested
    expect(where()).toBe("/runs");
    fireEvent.change(input, { target: { value: "my-suite" } });
    fireEvent.submit(input.form!);
    await screen.findByText(FAIL.run_id);
    expect(where()).toBe("/runs?suite=my-suite");
  });

  it("dates are UTC days: the end day is inclusive, so the API gets the day after", async () => {
    const { calls } = fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS])),
      [runsKey(filtered({ from: "2026-12-01" }))]: json(makePage([PASS])),
      [runsKey(filtered({ from: "2026-12-01", to: "2026-12-31" }))]: json(makePage([PASS])),
    });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    fireEvent.change(screen.getByLabelText("Started from (UTC)"), { target: { value: "2026-12-01" } });
    await waitFor(() => expect(where()).toBe("/runs?from=2026-12-01"));
    fireEvent.change(screen.getByLabelText("Started to (UTC)"), { target: { value: "2026-12-31" } });
    await waitFor(() => expect(where()).toBe("/runs?from=2026-12-01&to=2026-12-31"));
    const last = decodeURIComponent(runCalls(calls).at(-1) ?? "");
    expect(last).toContain("started_from=2026-12-01T00:00:00Z");
    expect(last).toContain("started_to=2027-01-01T00:00:00Z");
  });

  it("moving the start after the end clears the end instead of asking for an empty range", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey(filtered({ from: "2026-12-01", to: "2026-12-05" }))]: json(makePage([PASS])),
      [runsKey(filtered({ from: "2026-12-20" }))]: json(makePage([PASS])),
    });
    renderApp("/runs?from=2026-12-01&to=2026-12-05");
    await screen.findByText(PASS.run_id);
    fireEvent.change(screen.getByLabelText("Started from (UTC)"), { target: { value: "2026-12-20" } });
    await waitFor(() => expect(where()).toBe("/runs?from=2026-12-20"));
  });
});

describe("the version filter", () => {
  it("is a dropdown of configuration identities when the list is complete, and selects by hash", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: json(makePage([PASS])), [runsKey(filtered({ config: SHA_A }))]: json(makePage([PASS])),
    });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    const select = (await screen.findByLabelText("Version")) as HTMLSelectElement;
    expect([...select.options].map((o) => o.textContent)).toEqual(["All versions", `vx · ${SHA_A.slice(0, 12)} (3 runs)`, expect.stringContaining("vy ·")]);
    fireEvent.change(select, { target: { value: SHA_A } });
    await waitFor(() => expect(where()).toBe(`/runs?config=${SHA_A}`));
  });

  it("never offers an incomplete dropdown: with more versions than were listed it asks for a name", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions(150, 2)), [runsKey()]: json(makePage([PASS])) });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    expect(await screen.findByLabelText("Version name")).toBeTruthy();
    expect(screen.queryByRole("option", { name: "All versions" })).toBeNull();
  });

  it("falls back to a name field when the version list cannot be loaded, and the runs still load", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json({ detail: "database unavailable" }, 503), [runsKey()]: json(makePage([PASS])) });
    renderApp("/runs");
    expect(await screen.findByText(PASS.run_id)).toBeTruthy();
    expect(screen.getByLabelText("Version name")).toBeTruthy();
  });
});

describe("empty and failing states", () => {
  it("no runs stored at all", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()), [runsKey()]: json(makePage([])) });
    renderApp("/runs");
    expect(await screen.findByText("No runs stored yet")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("no run matches: say so and offer to clear the filters", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey(filtered({ verdict: "FAIL" }))]: json(makePage([])), [runsKey()]: json(makePage([PASS])),
    });
    renderApp("/runs?verdict=FAIL");
    expect(await screen.findByText("No runs match these filters")).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: "Clear filters" }).at(-1)!);
    await screen.findByText(PASS.run_id);
    expect(where()).toBe("/runs");
  });

  it("a page past the end explains itself and goes to the last page", async () => {
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey({ page: 5 })]: json(makePage([], 45, { offset: 80 })),
      [runsKey({ page: 3 })]: json(makePage([PASS], 45, { offset: 40 })),
    });
    renderApp("/runs?page=5");
    expect(await screen.findByText("Page 5 is past the end")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Go to the last page" }));
    await screen.findByText(PASS.run_id);
    expect(where()).toBe("/runs?page=3");
  });

  it("an API failure shows an error with a working retry", async () => {
    let healthy = false;
    fakeApi({
      "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()),
      [runsKey()]: () => (healthy ? json(makePage([PASS])) : json({ detail: "database unavailable" }, 503)),
    });
    renderApp("/runs");
    expect((await screen.findAllByText("Database unavailable")).length).toBeGreaterThan(0);
    healthy = true;
    fireEvent.click(screen.getAllByRole("button", { name: "Retry" }).at(-1)!);
    expect(await screen.findByText(PASS.run_id)).toBeTruthy();
  });
});

describe("the result-state legend", () => {
  it("is collapsed reference, and defines all four states with their own chips", async () => {
    fakeApi({ "/health": json(HEALTH_OK), [VERSIONS]: json(makeVersions()), [runsKey()]: json(makePage([PASS])) });
    renderApp("/runs");
    await screen.findByText(PASS.run_id);
    const legend = screen.getByText("What do the result states mean?").closest("details")!;
    expect(legend.open).toBe(false);
    expect([...legend.querySelectorAll("[data-result]")].map((el) => el.getAttribute("data-result"))).toEqual(["pass", "fail", "inconclusive", "error"]);
    expect(legend.textContent).toContain("a failed judge assertion also fails a trial but is never critical and never overrides a deterministic check");
    expect(legend.textContent).not.toMatch(/a judge never overrides it/);
  });
});
