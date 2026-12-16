import { describe, expect, it } from "vitest";
import {
  DEFAULT_VIEW,
  MAX_OFFSET,
  NO_FILTERS,
  ariaSort,
  hasFilters,
  isDay,
  lastPage,
  nextSort,
  parseRunsView,
  toApiQuery,
  toSearchParams,
  withChange,
} from "./runsQuery";

const parse = (query: string) => parseRunsView(new URLSearchParams(query));
const SHA = "ab".repeat(32);

describe("parseRunsView", () => {
  it("an empty URL is the default view with nothing ignored", () => {
    expect(parse("")).toEqual({ view: DEFAULT_VIEW, ignored: [] });
  });

  it("reads every valid parameter", () => {
    const { view, ignored } = parse(
      `verdict=FAIL&status=completed&suite=shopdesk-rag&config=${SHA}&version=v3&from=2026-12-01&to=2026-12-14&sort=run_id&size=50&page=3`,
    );
    expect(ignored).toEqual([]);
    expect(view).toEqual({
      filters: { verdict: "FAIL", status: "completed", suite: "shopdesk-rag", config: SHA, version: "v3", from: "2026-12-01", to: "2026-12-14" },
      sort: "run_id",
      size: 50,
      page: 3,
    });
  });

  it.each([
    ["verdict=pass", "verdict"],
    ["verdict=DROP", "verdict"],
    ["status=done", "status"],
    ["suite=Bad Suite", "suite"],
    ["suite=../x", "suite"],
    ["config=abc", "config"],
    ["version=", "version"],
    ["from=2026-02-31", "from"],
    ["from=yesterday", "from"],
    ["to=2026-13-01", "to"],
    ["sort=persisted_at", "sort"],
    ["sort=-suite_id", "sort"],
    ["size=7", "size"],
    ["size=1000", "size"],
    ["page=0", "page"],
    ["page=-1", "page"],
    ["page=1.5", "page"],
    ["page=abc", "page"],
  ])("ignores %s, names it, and falls back to the default", (query, name) => {
    const { view, ignored } = parse(query);
    expect(ignored).toEqual([name]);
    expect(view).toEqual(DEFAULT_VIEW);
  });

  it("ignores a page the API would refuse (offset above the cap)", () => {
    expect(parse("page=501&size=20").view.page).toBe(501); // offset 10,000 is the last one the API allows
    expect(parse("page=502&size=20").ignored).toEqual(["page"]); // offset 10,020 is refused
    expect(parse(`page=${MAX_OFFSET}&size=100`).ignored).toEqual(["page"]);
  });

  it("ignores an inverted date range (the API would answer 422)", () => {
    const { view, ignored } = parse("from=2026-12-10&to=2026-12-01");
    expect(ignored).toEqual(["to"]);
    expect(view.filters).toMatchObject({ from: "2026-12-10", to: null });
  });

  it("keeps valid parameters when others are invalid", () => {
    const { view, ignored } = parse("verdict=FAIL&sort=bogus&page=2");
    expect(ignored).toEqual(["sort"]);
    expect(view).toMatchObject({ filters: { verdict: "FAIL" }, sort: "-started_at", page: 2 });
  });

  it("never lets hostile text through", () => {
    const { view } = parse("suite=x'; DROP TABLE runs; --&version=" + "v".repeat(300));
    expect(view.filters.suite).toBeNull();
    expect(view.filters.version).toBeNull();
  });
});

describe("toSearchParams", () => {
  it("is the shortest URL: defaults are omitted", () => {
    expect(toSearchParams(DEFAULT_VIEW).toString()).toBe("");
    expect(toSearchParams({ ...DEFAULT_VIEW, page: 1 }).toString()).toBe("");
  });

  it("round-trips any valid view", () => {
    const view = parse(`verdict=INCONCLUSIVE&suite=s-1&from=2026-01-02&sort=-finished_at&size=100&page=2`).view;
    expect(parseRunsView(toSearchParams(view)).view).toEqual(view);
    expect(toSearchParams(view).toString()).toBe("verdict=INCONCLUSIVE&suite=s-1&from=2026-01-02&sort=-finished_at&size=100&page=2");
  });
});

describe("withChange (what resets the page)", () => {
  const onPage3 = { ...DEFAULT_VIEW, page: 3 };

  it("changing a filter starts again at page 1", () => {
    expect(withChange(onPage3, { filters: { verdict: "FAIL" } }).page).toBe(1);
  });

  it("changing the sort starts again at page 1", () => {
    expect(withChange(onPage3, { sort: "run_id" }).page).toBe(1);
  });

  it("changing the page size starts again at page 1", () => {
    expect(withChange({ ...onPage3, size: 20 }, { size: 50 }).page).toBe(1);
  });

  it("changing only the page keeps every filter, the sort and the size", () => {
    const view = { filters: { ...NO_FILTERS, verdict: "FAIL" as const }, sort: "run_id" as const, size: 50 as const, page: 1 };
    expect(withChange(view, { page: 4 })).toEqual({ ...view, page: 4 });
  });

  it("a filter patch changes only that filter", () => {
    const view = withChange(DEFAULT_VIEW, { filters: { suite: "x" } });
    expect(withChange(view, { filters: { verdict: "PASS" } }).filters).toMatchObject({ suite: "x", verdict: "PASS" });
  });
});

describe("toApiQuery", () => {
  it("sends nulls for unset filters, the sort, the limit and the offset", () => {
    expect(toApiQuery(DEFAULT_VIEW)).toEqual({
      verdict: null, status: null, suite_id: null, config_sha256: null, version: null,
      started_from: null, started_to: null, sort: "-started_at", limit: 20, offset: 0,
    });
  });

  it("turns a page into an offset", () => {
    expect(toApiQuery({ ...DEFAULT_VIEW, size: 50, page: 3 })).toMatchObject({ limit: 50, offset: 100 });
  });

  it("maps UTC days to the API's range: the end day is inclusive, so the API gets the day after", () => {
    const query = toApiQuery({ ...DEFAULT_VIEW, filters: { ...NO_FILTERS, from: "2026-12-01", to: "2026-12-31" } });
    expect(query.started_from).toBe("2026-12-01T00:00:00Z");
    expect(query.started_to).toBe("2027-01-01T00:00:00Z"); // year rollover
    const single = toApiQuery({ ...DEFAULT_VIEW, filters: { ...NO_FILTERS, from: "2026-02-28", to: "2026-02-28" } });
    expect(single.started_to).toBe("2026-03-01T00:00:00Z"); // one day, from 00:00 to 24:00
  });

  it("maps the other filters one to one", () => {
    const query = toApiQuery({ ...DEFAULT_VIEW, filters: { ...NO_FILTERS, verdict: "FAIL", status: "incomplete", suite: "s", config: SHA, version: "v1" } });
    expect(query).toMatchObject({ verdict: "FAIL", status: "incomplete", suite_id: "s", config_sha256: SHA, version: "v1" });
  });
});

describe("helpers", () => {
  it("isDay rejects calendar days that do not exist", () => {
    expect(isDay("2026-12-14")).toBe(true);
    expect(isDay("2028-02-29")).toBe(true);
    expect(isDay("2026-02-29")).toBe(false);
    expect(isDay("2026-4-1")).toBe(false);
  });

  it("hasFilters ignores sort, size and page", () => {
    expect(hasFilters(NO_FILTERS)).toBe(false);
    expect(hasFilters({ ...NO_FILTERS, from: "2026-01-01" })).toBe(true);
  });

  it("lastPage is at least 1 and rounds up", () => {
    expect([lastPage(0, 20), lastPage(20, 20), lastPage(21, 20), lastPage(5, 100)]).toEqual([1, 1, 2, 1]);
  });
});

describe("sorting", () => {
  it("clicking a time column starts newest first, then flips", () => {
    expect(nextSort("run_id", "started")).toBe("-started_at");
    expect(nextSort("-started_at", "started")).toBe("started_at");
    expect(nextSort("started_at", "started")).toBe("-started_at");
    expect(nextSort("-started_at", "finished")).toBe("-finished_at");
  });

  it("run id starts ascending, then flips", () => {
    expect(nextSort("-started_at", "run")).toBe("run_id");
    expect(nextSort("run_id", "run")).toBe("-run_id");
    expect(nextSort("-run_id", "run")).toBe("run_id");
  });

  it("suite has only an ascending sort, so a second click returns to the default", () => {
    expect(nextSort("-started_at", "suite")).toBe("suite_id");
    expect(nextSort("suite_id", "suite")).toBe("-started_at");
  });

  it("reports aria-sort for the active column only", () => {
    expect(ariaSort("-started_at", "started")).toBe("descending");
    expect(ariaSort("started_at", "started")).toBe("ascending");
    expect(ariaSort("-started_at", "finished")).toBe("none");
    expect(ariaSort("suite_id", "suite")).toBe("ascending");
  });
});
