type ApiErrorKind =
  /** The request never produced an HTTP response (API stopped, proxy down, offline). */
  | "network"
  /** The API (or the dev proxy) answered with an error status. */
  | "http"
  /** A success status, but the body was not the JSON this client expects. */
  | "invalid_response";

/**
 * Every failure of the API client. `message` is safe to show to a user: it is built from fixed
 * text and the API's own fixed `detail` strings, never from a response body or a stack trace.
 */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly detail: string | null;

  constructor(kind: ApiErrorKind, message: string, status: number | null = null, detail: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.detail = detail;
  }

  /** The API process cannot be reached at all (no response, or the dev proxy's own failure). */
  get unreachable(): boolean {
    if (this.kind === "network") return true;
    // The dev proxy answers 5xx with no JSON `detail` when nothing listens on the API port; the
    // API itself always sends a JSON detail (404, 422, 503 "database unavailable").
    return this.kind === "http" && this.status !== null && this.status >= 500 && this.detail === null;
  }

  /** The API is up but PostgreSQL is not (its fixed 503). */
  get databaseUnavailable(): boolean {
    return this.kind === "http" && this.status === 503 && this.detail === "database unavailable";
  }

  get notFound(): boolean {
    return this.kind === "http" && this.status === 404;
  }
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  return new ApiError("network", "Could not reach the AgentTrace API.");
}
