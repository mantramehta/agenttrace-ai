import { afterEach, describe, expect, it, vi } from "vitest";
import { buildUrl, api } from "./client";
import { ApiError } from "./errors";
import { HEALTH_OK, fakeApi, json } from "../test/helpers";
import { lastRequest, resetTelemetry } from "./telemetry";

afterEach(() => {
  vi.unstubAllGlobals();
  resetTelemetry();
});

describe("buildUrl", () => {
  it("uses the same-origin /api prefix and omits empty values", () => {
    expect(buildUrl("/runs")).toBe("/api/runs");
    expect(buildUrl("/runs", { verdict: "FAIL", limit: 5, offset: 0, suite_id: undefined, version: null, sort: "" })).toBe(
      "/api/runs?verdict=FAIL&limit=5&offset=0",
    );
  });

  it("encodes values so they cannot change the query", () => {
    expect(buildUrl("/runs", { version: "a&limit=999#x y" })).toBe("/api/runs?version=a%26limit%3D999%23x+y");
  });
});

describe("requests", () => {
  it("are anonymous, read-only, uncached GETs", async () => {
    const { calls } = fakeApi({ "/runs?limit=1": json({ items: [], total: 0, limit: 1, offset: 0 }) });
    await api.listRuns({ limit: 1 });
    const init = calls[0]?.init;
    expect(init?.method).toBe("GET");
    expect(init?.credentials).toBe("omit");
    expect(init?.cache).toBe("no-store");
    expect(init?.referrerPolicy).toBe("no-referrer");
    expect(init?.body).toBeUndefined();
    expect(Object.keys(init?.headers ?? {})).toEqual(["Accept"]); // no Authorization, no cookies
  });

  it("encodes path segments", async () => {
    const { calls } = fakeApi({ "/runs/a%2Fb%3F": json({}) });
    await api.getRun("a/b?");
    expect(calls[0]?.url).toBe("/api/runs/a%2Fb%3F");
  });

  it("builds every endpoint the API has", async () => {
    const { calls } = fakeApi({
      "/runs/run-x": json({}),
      "/runs/run-x/cases": json({}),
      "/trials/7": json({}),
      "/trials/7/trace": json({}),
      "/trials/7/assertions": json({}),
      "/trials/7/judge": json({}),
      "/versions?limit=2&offset=4": json({}),
      "/comparisons?baseline=run-a&candidate=run-b": json({}),
    });
    await api.getRun("run-x");
    await api.getRunCases("run-x");
    await api.getTrial(7);
    await api.getTrialTrace(7);
    await api.getTrialAssertions(7);
    await api.getTrialJudge(7);
    await api.listVersions({ limit: 2, offset: 4 });
    await api.compare("run-a", "run-b");
    expect(calls).toHaveLength(8);
  });

  it("keeps money as the exact string the API sent", async () => {
    const exact = "0.00000176";
    fakeApi({ "/runs?limit=1": json({ items: [{ cost: { embedding_upper_bound_usd: exact } }], total: 1 }) });
    const page = await api.listRuns({ limit: 1 });
    const first = page.items[0] as unknown as { cost: { embedding_upper_bound_usd: unknown } };
    expect(first.cost.embedding_upper_bound_usd).toBe(exact);
    expect(typeof first.cost.embedding_upper_bound_usd).toBe("string");
  });
});

describe("errors", () => {
  it("maps a 404 to the API's own fixed detail", async () => {
    fakeApi({ "/trials/9": json({ detail: "trial not found" }, 404) });
    const error = await api.getTrial(9).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ kind: "http", status: 404, detail: "trial not found", message: "trial not found" });
    expect((error as ApiError).notFound).toBe(true);
    expect((error as ApiError).unreachable).toBe(false);
  });

  it("summarizes validation errors without echoing the input", async () => {
    const hostile = "<script>alert(1)</script>";
    fakeApi({ "/runs?limit=999": json({ detail: [{ msg: "x", input: hostile }] }, 422) });
    const error = (await api.listRuns({ limit: 999 }).catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(422);
    expect(error.message).toBe("invalid request parameters");
    expect(error.message).not.toContain(hostile);
  });

  it("tells a stopped API (the proxy's empty 5xx) from a database outage", async () => {
    fakeApi({
      "/runs?limit=1": new Response("", { status: 500 }),
      "/versions": json({ detail: "database unavailable" }, 503),
    });
    const proxyFailure = (await api.listRuns({ limit: 1 }).catch((e: unknown) => e)) as ApiError;
    expect(proxyFailure.unreachable).toBe(true);
    expect(proxyFailure.databaseUnavailable).toBe(false);
    const dbDown = (await api.listVersions().catch((e: unknown) => e)) as ApiError;
    expect(dbDown.databaseUnavailable).toBe(true);
    expect(dbDown.unreachable).toBe(false);
  });

  it("treats the dev proxy's real 502 (observed with the API stopped) as unreachable", async () => {
    fakeApi({ "/runs?limit=1": new Response("", { status: 502, headers: { "Content-Type": "text/plain" } }) });
    const error = (await api.listRuns({ limit: 1 }).catch((e: unknown) => e)) as ApiError;
    expect(error).toMatchObject({ kind: "http", status: 502, detail: null });
    expect(error.unreachable).toBe(true);
  });

  it("reports a network failure as unreachable, with no raw error text", async () => {
    fakeApi({ "/runs?limit=1": new TypeError("fetch failed: connect ECONNREFUSED 127.0.0.1:8000 secret-host") });
    const error = (await api.listRuns({ limit: 1 }).catch((e: unknown) => e)) as ApiError;
    expect(error.kind).toBe("network");
    expect(error.unreachable).toBe(true);
    expect(error.message).toBe("Could not reach the AgentTrace API.");
  });

  it("rejects a success response that is not JSON", async () => {
    fakeApi({ "/versions": new Response("<html>", { status: 200 }) });
    const error = (await api.listVersions().catch((e: unknown) => e)) as ApiError;
    expect(error.kind).toBe("invalid_response");
  });

  it("lets an abort through unchanged, so callers can ignore it", async () => {
    const controller = new AbortController();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new DOMException("aborted", "AbortError");
      }),
    );
    controller.abort();
    await expect(api.listRuns(undefined, { signal: controller.signal })).rejects.toMatchObject({ name: "AbortError" });
  });
});

describe("health", () => {
  it("returns the Health body of a 200", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    expect(await api.health()).toEqual(HEALTH_OK);
  });

  it("treats the 503 Health body as a result, not an exception", async () => {
    const down = { status: "unavailable", database: "unavailable", schema_revision: null, expected_revision: "7751e3481bb0" };
    fakeApi({ "/health": json(down, 503) });
    expect(await api.health()).toEqual(down);
  });

  it("fails when the answer is not a Health body (e.g. the proxy's error)", async () => {
    fakeApi({ "/health": new Response("", { status: 500 }) });
    const error = (await api.health().catch((e: unknown) => e)) as ApiError;
    expect(error.unreachable).toBe(true);
  });
});

describe("request telemetry", () => {
  it("records method, path, status and a measured latency", async () => {
    fakeApi({ "/runs?limit=1": json({ items: [], total: 0, limit: 1, offset: 0 }) });
    await api.listRuns({ limit: 1 });
    expect(lastRequest()).toMatchObject({ method: "GET", path: "/api/runs?limit=1", status: 200 });
    expect(lastRequest()?.ms).toBeGreaterThanOrEqual(0);
  });

  it("records an error status, and a missing response as null", async () => {
    fakeApi({ "/trials/9": json({ detail: "trial not found" }, 404), "/runs?limit=1": new TypeError("down") });
    await api.getTrial(9).catch(() => undefined);
    expect(lastRequest()).toMatchObject({ path: "/api/trials/9", status: 404 });
    await api.listRuns({ limit: 1 }).catch(() => undefined);
    expect(lastRequest()).toMatchObject({ path: "/api/runs?limit=1", status: null });
  });

  it("does not record the health poll", async () => {
    fakeApi({ "/health": json(HEALTH_OK) });
    await api.health();
    expect(lastRequest()).toBeNull();
  });
});
