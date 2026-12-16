// Friendly names for the generated contract (schema.d.ts, produced from the API's OpenAPI schema
// by `npm run api:generate`). Nothing here is hand-copied from the backend: if the API changes,
// `npm run api:check` fails until the types are regenerated, and the compiler then points at
// every place that needs updating.
//
// Money fields are exact decimal STRINGS ("0.00000176"), never numbers: converting one to a float would
// round it. `null` means unknown or not recorded, and "0" is a known zero.
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type Health = Schemas["Health"];
export type RunPage = Schemas["RunPage"];
export type RunSummary = Schemas["RunSummary"];
export type RunDetail = Schemas["RunDetail"];
export type RunCases = Schemas["RunCases"];
export type TrialSummary = Schemas["TrialSummary"];
export type TrialDetail = Schemas["TrialDetail"];
export type TrialTraces = Schemas["TrialTraces"];
export type TrialAssertions = Schemas["TrialAssertions"];
export type TrialJudge = Schemas["TrialJudge"];
export type VersionPage = Schemas["VersionPage"];
export type ComparisonView = Schemas["ComparisonView"];

/** The filters, sorting and paging `GET /runs` accepts. */
export type RunsQuery = NonNullable<paths["/runs"]["get"]["parameters"]["query"]>;
export type VersionsQuery = NonNullable<paths["/versions"]["get"]["parameters"]["query"]>;
