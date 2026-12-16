import { vi } from "vitest";

type Handler = Response | (() => Response | Promise<Response>) | Error;

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export const HEALTH_OK = {
  status: "ok",
  database: "ok",
  schema_revision: "7751e3481bb0",
  expected_revision: "7751e3481bb0",
};

/**
 * Replace `fetch` with a fake API. Keys are `/path` or `/path?query` exactly as the client builds
 * them after the `/api` prefix; an unlisted URL fails the test loudly instead of hitting a network.
 */
export function fakeApi(handlers: Record<string, Handler>) {
  const calls: { url: string; init: RequestInit | undefined }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    const key = url.replace(/^\/api/, "");
    const handler = handlers[key];
    if (handler === undefined) throw new Error(`unexpected request: ${url}`);
    if (handler instanceof Error) throw handler;
    return handler instanceof Response ? handler.clone() : handler();
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}
