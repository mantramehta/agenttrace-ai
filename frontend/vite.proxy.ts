/**
 * Where the dev server forwards `/api/*`. Kept in its own module so it can be unit tested.
 *
 * The API has no authentication, so the frontend may only ever talk to a LOOPBACK address, and
 * the URL may not carry credentials. Error messages never echo the value (it could contain a
 * secret someone pasted by mistake).
 */
export const DEFAULT_API_URL = "http://127.0.0.1:8000";

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

export function resolveApiTarget(raw: string | undefined): string {
  const value = raw?.trim() ? raw.trim() : DEFAULT_API_URL;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error("AGENTTRACE_API_URL is not a valid URL");
  }
  if (url.protocol !== "http:") {
    throw new Error("AGENTTRACE_API_URL must use http: (a local API has no TLS)");
  }
  if (!LOOPBACK_HOSTS.has(url.hostname)) {
    throw new Error(
      "AGENTTRACE_API_URL must be a loopback address (127.0.0.1, localhost or [::1]): the API has no authentication",
    );
  }
  if (url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("AGENTTRACE_API_URL must be a bare origin such as http://127.0.0.1:8000");
  }
  return url.origin;
}
