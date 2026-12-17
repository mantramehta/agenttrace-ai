import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TrialJudge, TrialTraces } from "../api/types";
import { resetTelemetry } from "../api/telemetry";
import { JUDGE_SCOPE } from "../components/JudgePanel";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import { makeAssertion, makeJudge, makeJudgeResult, makeSpan, makeTrace, makeTrialDetail, spanId } from "../test/fixtures";
import { renderApp } from "../test/harness";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetTelemetry();
});

// Markers in places that must stay out of the page until the user reveals them. All synthetic.
const SYSTEM = "MARKER-SYSTEM-PROMPT";
const QUESTION = "MARKER-CUSTOMER-QUESTION";
const ANSWER = "MARKER-MODEL-ANSWER";
const REASONING = "MARKER-PROVIDER-REASONING";
const ARGUMENT = "MARKER-TOOL-ARGUMENT";
const QUERY = "MARKER-SEARCH-QUERY";
const CLAIM = "MARKER-CLAIM-TEXT";
const EXPLANATION = "MARKER-JUDGE-EXPLANATION";
const HIDDEN = [SYSTEM, QUESTION, ANSWER, REASONING, ARGUMENT, QUERY, CLAIM, EXPLANATION];

const at = (s: string) => `2026-12-01T10:00:0${s}Z`;

// Shaped like the real recorded agent traces: an agent root, model calls and tools under it, and a retrieval
// under its search tool. One tool errored and the last model call never finished.
const agent = makeTrace([
  makeSpan(0, { kind: "agent", name: "agent.run", start_time: at("0.000000"), end_time: at("4.000000"), duration_ms: 4000, attributes: { "agent.status": "completed" } }),
  makeSpan(1, {
    kind: "llm", name: "chat synthetic-model", parent_span_id: spanId(0), start_time: at("0.000250"), end_time: at("1.000000"), duration_ms: 999.7512,
    input: { system: SYSTEM, messages: [{ role: "user", content: [{ type: "text", text: QUESTION, provider_raw: null }] }] },
    output: { content: [{ type: "text", text: ANSWER, provider_raw: { type: "thinking", thinking: REASONING } }], stop_reason: "end_turn" },
    attributes: { "gen_ai.usage.input_tokens": 1360, "gen_ai.usage.output_tokens": 107, "gen_ai.request.model": "synthetic-model", "gen_ai.response.model": "synthetic-model", "agenttrace.llm.attempt_status_codes": [529, 200], "agenttrace.llm.attempt_categories": ["overloaded", "ok"], "agenttrace.llm.attempt_durations_ms": [12.5, 980], "agenttrace.llm.retry_waits_ms": [0, 500] },
  }),
  makeSpan(2, { kind: "tool", name: "execute_tool search_policies", parent_span_id: spanId(0), start_time: at("1.100000"), end_time: at("1.235485"), duration_ms: 135.4853, input: { arguments: { query: ARGUMENT } } }),
  makeSpan(3, {
    kind: "retrieval", name: "retrieve search_policies", parent_span_id: spanId(2), start_time: at("1.100100"), end_time: at("1.235000"), duration_ms: 134.9,
    input: { query: QUERY },
    output: { candidates: [{ rank: 1, chunk_id: "synthetic-doc#chunk-a", doc_version: 1, score: 0.568587116815, supplied: true, omitted_reason: null }, { rank: 2, chunk_id: "synthetic-doc#chunk-b", doc_version: 2, score: 0.5, supplied: false, omitted_reason: "budget" }] },
  }),
  makeSpan(4, { kind: "tool", name: "execute_tool get_order", parent_span_id: spanId(0), status: "error", start_time: at("1.300000"), end_time: at("1.300480"), duration_ms: 0.4789, error: { type: "TimeoutError", message: "the synthetic backend timed out" } }),
  makeSpan(5, { kind: "llm", name: "chat synthetic-model", parent_span_id: spanId(0), status: "incomplete", start_time: at("2.000000"), end_time: null, duration_ms: null }),
]);
const judgeTrace = makeTrace(
  [
    makeSpan(10, { kind: "judge", name: "judge groundedness", start_time: at("4.100000"), end_time: at("5.000000"), duration_ms: 900 }),
    makeSpan(11, { kind: "llm", name: "chat judge-model", parent_span_id: spanId(10), start_time: at("4.100500"), end_time: at("4.999000"), duration_ms: 898.5 }),
  ],
  { trace_id: "00000000-0000-4000-9000-000000000002", role: "judge", name: "synthetic-suite/case-a/trial-0/judge", start_time: at("4.100000"), end_time: at("5.000000"), duration_ms: 900 },
);
const traces: TrialTraces = { trial_id: 44, agent, judge: judgeTrace };

const judged = makeJudge(
  [
    makeJudgeResult({
      verdict: "unsupported",
      cost_usd: "0.0003724",
      input_tokens: 1319,
      output_tokens: 481,
      passages: [
        { citation_id: "synthetic-doc#chunk-a", doc_version: 1, content_sha256: "d4".repeat(32) },
        { citation_id: "synthetic-doc#chunk-b", doc_version: 2, content_sha256: "e5".repeat(32) },
      ],
      claims: [
        { claim: CLAIM, classification: "supported", citation_ids: ["synthetic-doc#chunk-a"], cited: [], explanation: EXPLANATION },
        { claim: "second claim", classification: "unsupported", citation_ids: [], cited: [], explanation: "not in the passages" },
        { claim: "third claim", classification: "supported", citation_ids: ["synthetic-doc#chunk-a"], cited: [], explanation: "matches" },
      ],
    }),
  ],
  44,
  "failed",
);

function setup({ trace = json(traces), judge = json(judged) }: { trace?: Response | (() => Response | Promise<Response>); judge?: Response | (() => Response | Promise<Response>) } = {}) {
  const trial = makeTrialDetail({ trial_id: 44, outcome: "failed", finding: "failed", assertion_outcomes: { passed: 1 }, agent_trace_id: agent.trace_id, judge_trace_id: judgeTrace.trace_id });
  return fakeApi({
    "/health": json(HEALTH_OK),
    "/trials/44": json(trial),
    "/trials/44/assertions": json({ trial_id: 44, trial_outcome: "failed", assertions: [makeAssertion(0)] }),
    "/trials/44/trace": trace,
    "/trials/44/judge": judge,
  });
}

const tree = () => screen.getByRole("tree");
const items = () => within(tree()).getAllByRole("treeitem");
const details = () => screen.getByRole("region", { name: /^Span details/ });
const select = (index: number) => fireEvent.click(items()[index]!);
const pageText = () => document.body.textContent ?? "";

async function open() {
  renderApp("/trials/44");
  await screen.findByRole("tree");
  await screen.findByText(JUDGE_SCOPE);
}

describe("trace inspector", () => {
  it("keeps the agent and judge traces apart, one tab each", async () => {
    setup();
    await open();
    const tabs = within(screen.getByRole("tablist", { name: "Recorded traces" })).getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(["Agent trace6 spans", "Judge trace2 spans"]);
    expect(tabs[0]!.getAttribute("aria-selected")).toBe("true");
    expect(tree().getAttribute("aria-label")).toBe("Spans of the agent trace");
    fireEvent.click(tabs[1]!);
    expect(tree().getAttribute("aria-label")).toBe("Spans of the judge trace");
    expect(items().map((i) => i.getAttribute("aria-label"))).toEqual(["judge groundedness, judge, ok, 900.0 ms", "chat judge-model, llm, ok, 898.5 ms"]);
    expect(within(tree()).queryByText("agent.run")).toBeNull();
  });

  it("shows the recorded hierarchy: children under their parent, in recorded order", async () => {
    setup();
    await open();
    expect(items().map((i) => [i.getAttribute("aria-level"), i.getAttribute("aria-label")!.split(",")[0]])).toEqual([
      ["1", "agent.run"],
      ["2", "chat synthetic-model"],
      ["2", "execute_tool search_policies"],
      ["3", "retrieve search_policies"],
      ["2", "execute_tool get_order"],
      ["2", "chat synthetic-model"],
    ]);
    expect(items()[0]!.getAttribute("aria-expanded")).toBe("true");
    expect(items()[1]!.getAttribute("aria-expanded")).toBeNull(); // a leaf
  });

  it("selects the first errored span first and shows its recorded error", async () => {
    setup();
    await open();
    expect(items()[4]!.getAttribute("aria-selected")).toBe("true");
    expect(details().getAttribute("aria-label")).toBe("Span details: execute_tool get_order");
    expect(within(details()).getByText("ERROR RECORDED ON THIS SPAN")).toBeTruthy();
    expect(within(details()).getByText("TimeoutError")).toBeTruthy();
    expect(pageText()).not.toContain("the synthetic backend timed out"); // the message is free text: hidden until revealed
    fireEvent.click(within(details()).getByRole("button", { name: "Show error message" }));
    expect(within(details()).getByText("the synthetic backend timed out")).toBeTruthy();
    expect(items()[4]!.getAttribute("data-status")).toBe("error");
  });

  it("is honest about a span that never finished", async () => {
    setup();
    await open();
    expect(within(items()[5]!).getByText("open")).toBeTruthy();
    select(5);
    expect(within(details()).getByText("not recorded: the span never finished")).toBeTruthy();
    expect(within(details()).getByText("unknown: the span never finished")).toBeTruthy();
    expect(within(details()).getAllByText("incomplete").length).toBeGreaterThan(0);
    expect(screen.getByText(/1 with errors · 1 unfinished/)).toBeTruthy();
  });

  it("shows recorded UTC times with their microseconds, and exact measured durations", async () => {
    setup();
    await open();
    select(2);
    expect(within(details()).getByText("2026-12-01 10:00:01.100000 UTC")).toBeTruthy();
    expect(within(details()).getByText("2026-12-01 10:00:01.235485 UTC")).toBeTruthy();
    expect(within(details()).getByText("135.5 ms")).toBeTruthy();
    expect(within(details()).getByText("(135.4853 ms measured)")).toBeTruthy();
    expect(within(details()).getByText("+1.10 s")).toBeTruthy();
    select(1);
    expect(within(details()).getByText("+0.25 ms")).toBeTruthy(); // 250 microseconds after the trace began
    // The trace summary labels its columns (UTC) and shows the exact recorded times.
    expect(screen.getByText("2026-12-01 10:00:00.000000")).toBeTruthy();
  });

  it("shows model usage and every attempt from the recorded attributes", async () => {
    setup();
    await open();
    select(1);
    const d = details();
    expect(within(d).getByText("1,360")).toBeTruthy(); // formatted in the usage strip (the attribute table shows 1360 raw)
    expect(within(d).getByText("Output tokens").nextElementSibling!.textContent).toBe("107");
    const attempts = within(d).getByRole("table");
    expect(within(attempts).getByText("Attempts (2)")).toBeTruthy();
    expect(within(attempts).getByText("529")).toBeTruthy();
    expect(within(attempts).getByText("overloaded")).toBeTruthy();
    // Usage not recorded is said so, never shown as zero.
    expect(within(d).getAllByText("not recorded").length).toBeGreaterThanOrEqual(2);
  });

  it("shows retrieval ranks and chunk ids, with scores exactly as recorded, and keeps the query hidden", async () => {
    setup();
    await open();
    select(3);
    const d = details();
    expect(within(d).getByText("Retrieval ranking (2)")).toBeTruthy();
    expect(within(d).getByText("synthetic-doc#chunk-a")).toBeTruthy();
    expect(within(d).getByText("0.568587116815")).toBeTruthy();
    expect(within(d).getByText("no (budget)")).toBeTruthy();
    expect(pageText()).not.toContain(QUERY);
  });

  it("moves between spans with the parent and child links", async () => {
    setup();
    await open();
    select(3);
    fireEvent.click(within(details()).getByRole("button", { name: "execute_tool search_policies" }));
    expect(details().getAttribute("aria-label")).toBe("Span details: execute_tool search_policies");
    fireEvent.click(within(details()).getByRole("button", { name: "retrieve search_policies" }));
    expect(details().getAttribute("aria-label")).toBe("Span details: retrieve search_policies");
  });
});

describe("recorded evidence stays hidden until revealed", () => {
  it("puts no input, output or reasoning in the page by default, on any span or tab", async () => {
    setup();
    await open();
    for (let i = 0; i < items().length; i++) {
      select(i);
      for (const marker of HIDDEN) expect(pageText(), `span ${i}`).not.toContain(marker);
    }
    fireEvent.click(screen.getByRole("tab", { name: /Judge trace/ }));
    for (const marker of HIDDEN) expect(pageText()).not.toContain(marker);
  });

  it("reveals input and output only on request, provider_raw only on a second request, and hides all again on another span", async () => {
    setup();
    await open();
    select(1);
    const d = details();
    fireEvent.click(within(d).getByRole("button", { name: "Show input" }));
    expect(within(d).getByRole("button", { name: "Hide input" }).getAttribute("aria-expanded")).toBe("true");
    expect(pageText()).toContain(SYSTEM);
    expect(pageText()).toContain(QUESTION);
    expect(pageText()).not.toContain(ANSWER);

    fireEvent.click(within(d).getByRole("button", { name: "Show output" }));
    expect(pageText()).toContain(ANSWER);
    expect(pageText()).not.toContain(REASONING); // the provider's raw block is masked
    expect(within(d).getByText(/1 provider_raw block is hidden/)).toBeTruthy();
    fireEvent.click(within(d).getByRole("button", { name: "Show provider_raw" }));
    expect(pageText()).toContain(REASONING);

    select(2); // another span: everything is hidden again
    for (const marker of HIDDEN) expect(pageText()).not.toContain(marker);
    select(1); // and coming back does not restore the reveal
    for (const marker of HIDDEN) expect(pageText()).not.toContain(marker);
  });

  it("renders evidence as text, never as HTML", async () => {
    const html = makeTrace([makeSpan(0, { input: { note: "<img src=x onerror=alert(1)><b>bold</b>" } })]);
    setup({ trace: json({ trial_id: 44, agent: html, judge: null }) });
    await open();
    fireEvent.click(within(details()).getByRole("button", { name: "Show input" }));
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("b")).toBeNull();
    expect(within(details()).getByText("<img src=x onerror=alert(1)><b>bold</b>")).toBeTruthy();
  });

  it("clips a huge value and shows the rest only when asked", async () => {
    const big = makeTrace([makeSpan(0, { output: "y".repeat(30_000) })]);
    setup({ trace: json({ trial_id: 44, agent: big, judge: null }) });
    await open();
    fireEvent.click(within(details()).getByRole("button", { name: "Show output" }));
    const pre = details().querySelector("pre")!;
    expect(pre.textContent).toHaveLength(12_000);
    fireEvent.click(within(details()).getByRole("button", { name: /Show all 30,000/ }));
    expect(details().querySelector("pre")!.textContent).toHaveLength(30_000);
  });

  it("says so when nothing was recorded, offering no reveal", async () => {
    setup({ trace: json({ trial_id: 44, agent: makeTrace([makeSpan(0)]), judge: null }) });
    await open();
    expect(within(details()).getByText("No input was recorded.")).toBeTruthy();
    expect(within(details()).queryByRole("button", { name: "Show input" })).toBeNull();
  });
});

describe("privacy review: no alternate field carries evidence while the primary sections are collapsed", () => {
  const SECRET_ERROR = "MARKER-ERROR-TEXT: invalid input_value={'query': 'MARKER-QUOTED-ARGUMENT'}";
  const SECRET_ATTR = "MARKER free text copied from the customer message";
  const leaky = makeTrace(
    [
      makeSpan(0, {
        kind: "agent", name: "agent.run",
        attributes: { "shopdesk.note": SECRET_ATTR, "gen_ai.request.model": "a model name with spaces", "gen_ai.response.finish_reasons": ["tool use with spaces"], "gen_ai.usage.input_tokens": 12 },
      }),
      makeSpan(1, { kind: "tool", name: "execute_tool get_order", parent_span_id: spanId(0), status: "error", error: { type: "ValidationError", message: SECRET_ERROR }, attributes: { "gen_ai.tool.call.id": "toolu_01ABC", "agenttrace.retrieval.corpus_sha256": "ab".repeat(32) } }),
    ],
    { attributes: { "agenttrace.source": "provider_run", "agenttrace.note": SECRET_ATTR }, status: "error", error: { type: "RuntimeError", message: "MARKER-TRACE-ERROR-TEXT" } },
  );

  async function openLeaky() {
    setup({ trace: json({ trial_id: 44, agent: leaky, judge: judgeTrace }) });
    await open();
  }
  const FORBIDDEN = ["MARKER-ERROR-TEXT", "MARKER-QUOTED-ARGUMENT", "MARKER free text", "MARKER-TRACE-ERROR-TEXT", "a model name with spaces", "tool use with spaces"];

  it("shows an error's type but not its message, which can quote tool arguments or prompts", async () => {
    await openLeaky();
    const d = details(); // the errored span is selected first
    expect(within(d).getByText("ValidationError")).toBeTruthy();
    expect(within(d).getByText(/hidden: free text/)).toBeTruthy();
    for (const m of FORBIDDEN) expect(pageText()).not.toContain(m);
  });

  it("keeps free-text attributes (span and trace) out of the page, and does not use them for the model summary", async () => {
    await openLeaky();
    select(0);
    for (const m of FORBIDDEN) expect(pageText()).not.toContain(m);
    expect(within(details()).getByText("shopdesk.note")).toBeTruthy(); // the key is metadata; the value is listed as hidden
    expect(within(details()).getByText("Attributes (4)")).toBeTruthy();
  });

  it("still shows identifier-shaped and numeric metadata, so useful metadata is not hidden", async () => {
    await openLeaky();
    expect(within(details()).getByText("toolu_01ABC")).toBeTruthy();
    expect(within(details()).getByText("ab".repeat(32))).toBeTruthy();
    expect(screen.getByText("provider_run")).toBeTruthy();
    select(0);
    expect(within(details()).getByText("12")).toBeTruthy();
  });

  it("reveals one message on request and hides it again on another span, and on another trace", async () => {
    await openLeaky();
    fireEvent.click(within(details()).getByRole("button", { name: "Show error message" }));
    expect(pageText()).toContain("MARKER-ERROR-TEXT");
    expect(within(details()).getByRole("button", { name: "Hide error message" }).getAttribute("aria-expanded")).toBe("true");
    select(0);
    expect(pageText()).not.toContain("MARKER-ERROR-TEXT");
    select(1);
    expect(pageText()).not.toContain("MARKER-ERROR-TEXT"); // coming back does not restore it

    fireEvent.click(within(details()).getByRole("button", { name: "Show error message" }));
    fireEvent.click(screen.getByRole("tab", { name: /Judge trace/ }));
    fireEvent.click(screen.getByRole("tab", { name: /Agent trace/ }));
    expect(pageText()).not.toContain("MARKER-ERROR-TEXT");
  });

  it("hides span input, output and provider reasoning again after switching traces", async () => {
    setup();
    await open();
    select(1);
    fireEvent.click(within(details()).getByRole("button", { name: "Show input" }));
    fireEvent.click(within(details()).getByRole("button", { name: "Show output" }));
    fireEvent.click(within(details()).getByRole("button", { name: "Show provider_raw" }));
    expect(pageText()).toContain(REASONING);
    fireEvent.click(screen.getByRole("tab", { name: /Judge trace/ }));
    fireEvent.click(screen.getByRole("tab", { name: /Agent trace/ }));
    for (const marker of HIDDEN) expect(pageText()).not.toContain(marker);
  });

  it("shows only fixed text and ids for judge fields: reasons and problems carry no claim text", async () => {
    setup({ judge: json(makeJudge([makeJudgeResult({ status: "invalid_response", verdict: null, reason: "the judge response failed validation", problems: ["claim 2 cites 1 id(s) that were not given to the judge"], claims: [] })], 44)) });
    await open();
    expect(screen.getByText("the judge response failed validation")).toBeTruthy();
    expect(screen.getByText("claim 2 cites 1 id(s) that were not given to the judge")).toBeTruthy();
    expect(pageText()).not.toContain(CLAIM);
  });
});

describe("keyboard", () => {
  it("moves through the tree with the arrow keys, Home and End, and collapses and expands branches", async () => {
    setup();
    await open();
    const first = items()[0]!;
    first.focus();
    fireEvent.click(first);
    const key = (k: string) => fireEvent.keyDown(document.activeElement!, { key: k });
    const selectedName = () => items().find((i) => i.getAttribute("aria-selected") === "true")!.getAttribute("aria-label")!.split(",")[0];

    key("ArrowDown");
    expect(selectedName()).toBe("chat synthetic-model");
    expect(document.activeElement).toBe(items()[1]); // focus follows, and only the selected row is tabbable
    expect(items().filter((i) => i.tabIndex === 0)).toHaveLength(1);
    key("ArrowDown");
    expect(selectedName()).toBe("execute_tool search_policies");
    key("ArrowRight"); // expanded: into the first child
    expect(selectedName()).toBe("retrieve search_policies");
    key("ArrowLeft"); // a leaf: to its parent
    expect(selectedName()).toBe("execute_tool search_policies");
    key("ArrowLeft"); // an expanded parent: collapse it
    expect(items()).toHaveLength(5);
    expect(items()[2]!.getAttribute("aria-expanded")).toBe("false");
    key("ArrowRight"); // expand again
    expect(items()).toHaveLength(6);
    key("End");
    expect(document.activeElement).toBe(items()[5]);
    key("Home");
    expect(selectedName()).toBe("agent.run");
  });

  it("collapsing a branch that holds the selection selects the collapsed span", async () => {
    setup();
    await open();
    select(3); // retrieval, under the search tool
    items()[0]!.focus();
    fireEvent.keyDown(items()[0]!, { key: "ArrowLeft" }); // collapse the root
    expect(items()).toHaveLength(1);
    expect(details().getAttribute("aria-label")).toBe("Span details: agent.run");
  });

  it("never traps focus: Tab and Shift+Tab are left to the browser in the tree and on the tabs", async () => {
    setup();
    await open();
    const tabbable = () => [...document.querySelectorAll<HTMLElement>("[role=treeitem], [role=tab]")].filter((e) => e.tabIndex === 0);
    expect(tabbable().map((e) => e.getAttribute("role"))).toEqual(["tab", "treeitem"]); // one stop for the tabs, one for the whole tree
    for (const el of tabbable()) {
      el.focus();
      expect(fireEvent.keyDown(el, { key: "Tab" })).toBe(true); // true = not default-prevented
      expect(fireEvent.keyDown(el, { key: "Tab", shiftKey: true })).toBe(true);
    }
    // After the tree, the next stop is inside the details, not back in the tree.
    const stops = [...document.querySelectorAll<HTMLElement>("button, a[href], [tabindex='0']")];
    const last = items().find((i) => i.tabIndex === 0)!;
    const after = stops[stops.indexOf(last) + 1]!;
    expect(details().contains(after) || after === last).toBe(true);
  });

  it("switches trace tabs with the arrow keys", async () => {
    setup();
    await open();
    const agentTab = screen.getByRole("tab", { name: /Agent trace/ });
    agentTab.focus();
    fireEvent.keyDown(agentTab, { key: "ArrowRight" });
    const judgeTab = screen.getByRole("tab", { name: /Judge trace/ });
    expect(judgeTab.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(judgeTab);
    fireEvent.keyDown(judgeTab, { key: "Home" });
    expect(screen.getByRole("tab", { name: /Agent trace/ }).getAttribute("aria-selected")).toBe("true");
  });

  it("stacks the tree above the details on small screens and puts them side by side from the xl breakpoint", async () => {
    setup();
    await open();
    const layout = tree().parentElement!.parentElement!;
    expect(layout.className).toMatch(/(^| )grid( |$)/);
    expect(layout.className).toContain("xl:grid-cols-2");
    expect(layout.className).not.toMatch(/(^| )grid-cols-/); // one column unless the screen is wide
  });
});

describe("missing traces and failures", () => {
  it("says which trace is not stored", async () => {
    setup({ trace: json({ trial_id: 44, agent: null, judge: null }) });
    renderApp("/trials/44");
    expect(await screen.findByText("No agent trace is stored for this trial.")).toBeTruthy();
    expect(screen.getByRole("tab", { name: /Agent trace/ }).textContent).toContain("not recorded");
    fireEvent.click(screen.getByRole("tab", { name: /Judge trace/ }));
    expect(screen.getByText(/No judge trace is stored for this trial/)).toBeTruthy();
  });

  it("a trace with no spans says so", async () => {
    setup({ trace: json({ trial_id: 44, agent: makeTrace([]), judge: null }) });
    renderApp("/trials/44");
    expect(await screen.findByText("This trace recorded no spans.")).toBeTruthy();
  });

  it("a failed trace request stays inside its panel, and Retry loads it", async () => {
    let fail = true;
    setup({ trace: () => (fail ? json({ detail: "database unavailable" }, 503) : json(traces)) });
    renderApp("/trials/44");
    const panel = (await screen.findByRole("heading", { name: /Execution traces/ })).closest("section")!;
    expect(await within(panel).findByText("Database unavailable")).toBeTruthy();
    expect(screen.getByText("All assertions (1)")).toBeTruthy(); // the rest of the trial is unaffected
    expect(await screen.findByText(JUDGE_SCOPE)).toBeTruthy();
    fail = false;
    fireEvent.click(within(panel).getByRole("button", { name: "Retry" }));
    expect(await within(panel).findByRole("tree")).toBeTruthy();
  });

  it("a failed judge request stays inside its panel", async () => {
    setup({ judge: new Response("", { status: 502 }) });
    renderApp("/trials/44");
    const panel = (await screen.findByRole("heading", { name: /Groundedness judge/ })).closest("section")!;
    expect(await within(panel).findByText("Cannot reach the API")).toBeTruthy();
    expect(await screen.findByRole("tree")).toBeTruthy();
  });

  it("a late answer for a trial the user has left is never shown", async () => {
    let release: (r: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => (release = resolve));
    const trial45 = makeTrialDetail({ trial_id: 45, assertion_outcomes: { passed: 1 } });
    fakeApi({
      "/health": json(HEALTH_OK),
      "/trials/44": json(makeTrialDetail({ trial_id: 44, assertion_outcomes: { passed: 1 } })),
      "/trials/44/assertions": json({ trial_id: 44, trial_outcome: "passed", assertions: [makeAssertion(0)] }),
      "/trials/44/judge": json(makeJudge([], 44)),
      "/trials/44/trace": () => pending,
      "/trials/45": json(trial45),
      "/trials/45/assertions": json({ trial_id: 45, trial_outcome: "passed", assertions: [makeAssertion(0)] }),
      "/trials/45/judge": json(makeJudge([], 45)),
      "/trials/45/trace": json({ trial_id: 45, agent: makeTrace([makeSpan(0, { name: "fresh-45" })]), judge: null }),
    });
    renderApp("/trials/44", ["/trials/45"]);
    await screen.findByText("Loading traces");
    fireEvent.click(screen.getByRole("button", { name: "test-back" }));
    expect(await screen.findByRole("treeitem", { name: /fresh-45/ })).toBeTruthy();
    await act(async () => {
      release(json({ trial_id: 44, agent: makeTrace([makeSpan(0, { name: "stale-44" })]), judge: null }));
      await pending;
    });
    expect(screen.queryByText("stale-44")).toBeNull();
    expect(screen.getByRole("treeitem", { name: /fresh-45/ })).toBeTruthy();
  });
});

describe("groundedness judge", () => {
  it("states its scope word for word and shows the stored trial outcome first", async () => {
    setup();
    await open();
    expect(JUDGE_SCOPE).toBe("The judge evaluates selected policy claims. It does not verify every statement or override deterministic safety checks.");
    const panel = screen.getByText(JUDGE_SCOPE).closest("section")!;
    expect(within(panel).getByText("synthetic judge note")).toBeTruthy(); // the API's own note, as sent
    const outcome = within(panel).getByText("Trial outcome (every assertion counts, including this judge's)").parentElement!;
    expect(within(outcome).getByText("failed").getAttribute("data-result")).toBe("fail");
  });

  it("shows status, verdict, each claim's classification and citations, and the passages", async () => {
    setup();
    await open();
    const panel = screen.getByText(JUDGE_SCOPE).closest("section")!;
    expect(within(panel).getByText("assessed")).toBeTruthy();
    expect(within(panel).getAllByText("unsupported")[0]!.getAttribute("data-result")).toBe("fail");
    expect(within(panel).getByText("Selected claims (3)")).toBeTruthy();
    expect(within(panel).getByText("1 unsupported")).toBeTruthy();
    expect(within(panel).getByText("2 supported")).toBeTruthy();
    const claims = [...panel.querySelectorAll("li[data-classification]")];
    expect(claims.map((c) => c.getAttribute("data-classification"))).toEqual(["supported", "unsupported", "supported"]); // recorded order
    expect(within(claims[0] as HTMLElement).getByText("synthetic-doc#chunk-a")).toBeTruthy();
    expect(within(claims[1] as HTMLElement).getByText("no passage")).toBeTruthy();
    const table = within(panel).getByRole("table");
    expect(within(table).getByText("claim 1, claim 3")).toBeTruthy();
    expect(within(table).getByText("no claim")).toBeTruthy();
    expect(within(table).getByText(`${"e5".repeat(6)}…`)).toBeTruthy();
  });

  it("keeps claim text and explanations hidden until revealed", async () => {
    setup();
    await open();
    expect(pageText()).not.toContain(CLAIM);
    expect(pageText()).not.toContain(EXPLANATION);
    fireEvent.click(screen.getByRole("button", { name: "Show claim text" }));
    expect(pageText()).toContain(CLAIM);
    expect(pageText()).toContain(EXPLANATION);
    fireEvent.click(screen.getByRole("button", { name: "Hide claim text" }));
    expect(pageText()).not.toContain(CLAIM);
  });

  it("shows tokens and the exact decimal cost, and says when they are not recorded", async () => {
    setup();
    await open();
    expect(screen.getByText("$0.0003724")).toBeTruthy(); // the API's decimal string, not a rounded float
    expect(screen.getByText("1,319")).toBeTruthy();
    cleanup();
    setup({ judge: json(makeJudge([makeJudgeResult({ cost_usd: null, input_tokens: null, output_tokens: null })], 44)) });
    await open();
    expect(screen.getByText("not recorded (no priced response)")).toBeTruthy();
    expect(within(screen.getByText(JUDGE_SCOPE).closest("section")!).getAllByText("not recorded").length).toBeGreaterThanOrEqual(2);
    cleanup();
    setup({ judge: json(makeJudge([makeJudgeResult({ cost_usd: "0" })], 44)) });
    await open();
    expect(screen.getByText("$0")).toBeTruthy(); // a known zero, distinct from not recorded
  });

  it("shows the template and model identity", async () => {
    setup();
    await open();
    expect(screen.getByText("synthetic-template-v1")).toBeTruthy();
    expect(screen.getByText("c3".repeat(32))).toBeTruthy();
    expect(screen.getByText("(requested and responded)")).toBeTruthy();
  });

  it.each([
    ["not_assessed", "not assessed", "inconclusive", "the answer had no policy content"],
    ["judge_error", "judge error", "error", "the judge request failed"],
    ["invalid_response", "invalid response", "error", "the judge's output was not valid"],
  ])("shows a %s result with its reason and no claims", async (status, label, kind, reason) => {
    setup({ judge: json(makeJudge([makeJudgeResult({ status, verdict: null, reason, problems: status === "invalid_response" ? ["claim 2 cites an unknown passage"] : [] })], 44)) });
    await open();
    expect(screen.getByText(label).getAttribute("data-result")).toBe(kind);
    expect(screen.getByText(reason)).toBeTruthy();
    expect(screen.getByText("no verdict (not assessed)")).toBeTruthy();
    expect(screen.getByText("No claims: the judge did not assess this answer.")).toBeTruthy();
    if (status === "invalid_response") expect(screen.getByText("claim 2 cites an unknown passage")).toBeTruthy();
    // An unusable judge response is an evaluator error, never presented as an agent failure.
    const note = screen.queryByRole("note");
    if (kind === "error") {
      expect(note?.textContent).toContain("Recorded as an ERROR");
      expect(note?.textContent).toContain("not a demonstrated agent failure");
      expect(note?.textContent).not.toMatch(/agent misbehaved|failed the trial/i);
    } else {
      expect(note).toBeNull(); // not assessed is merely inconclusive: no error note
    }
  });

  it("an assessed result carries no error note, and a failed verdict is shown as the judge's own finding", async () => {
    setup();
    await open();
    expect(screen.queryByRole("note")).toBeNull();
    const panel = screen.getByText(JUDGE_SCOPE).closest("section")!;
    expect(within(panel).queryByText(/Recorded as an ERROR/)).toBeNull();
  });

  it("never claims the judge cannot affect the outcome (the page and the corrected API note)", async () => {
    setup();
    await open();
    expect(pageText()).not.toMatch(/never decides the outcome|advisory evidence|decided by deterministic assertions|never changed by a judge/i);
    expect(screen.getByText("one non-critical assertion; counts toward the outcome")).toBeTruthy();
  });

  it("an assessed answer with no claims says so", async () => {
    setup({ judge: json(makeJudge([makeJudgeResult({ verdict: "no_assessable_claims" })], 44)) });
    await open();
    expect(screen.getByText("no assessable claims")).toBeTruthy();
    expect(screen.getByText("The judge found no policy claims it could assess in the answer.")).toBeTruthy();
  });

  it("says when no judge ran", async () => {
    setup({ judge: json(makeJudge([], 44, "failed")) });
    renderApp("/trials/44");
    expect(await screen.findByText("No judge ran for this trial.")).toBeTruthy();
  });

  it("flags a stored claim it cannot read instead of guessing", async () => {
    const odd: TrialJudge = makeJudge([makeJudgeResult({ verdict: "supported", claims: ["just a string", { classification: "supported", citation_ids: [] }] })], 44);
    setup({ judge: json(odd) });
    await open();
    expect(screen.getByText("Claim 1: this stored claim could not be read.")).toBeTruthy();
  });

  it("opens the judge trace from the judge result", async () => {
    setup();
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Open the judge trace" }));
    expect(screen.getByRole("tab", { name: /Judge trace/ }).getAttribute("aria-selected")).toBe("true");
    await vi.waitFor(() => expect(document.activeElement?.id).toBe("trace-tab-judge"));
  });
});
