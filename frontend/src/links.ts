/**
 * The only external addresses the app mentions: this project's own public GitHub repository, shown as
 * ordinary links the visitor may follow. Nothing here is fetched or embedded by the page, so the
 * Content-Security-Policy (`connect-src 'self'`) is unaffected. tests/security.test.ts allows exactly
 * these addresses (and nothing else external) in application code.
 */
const REPO = "https://github.com/mantramehta/agenttrace-ai";

export const REPO_URL = REPO;
/** The historical draft pull request that demonstrated the regression gate (never merged). */
export const GATE_EXAMPLE_URL = `${REPO}/pull/2`;
export const GATE_DOCS_URL = `${REPO}/blob/main/docs/ci-gate.md`;
