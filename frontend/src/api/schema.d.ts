export interface paths {
    "/comparisons": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Compare */
        get: operations["compare_comparisons_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/health": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Health */
        get: operations["health_health_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/runs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** List Runs */
        get: operations["list_runs_runs_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/runs/{run_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Run */
        get: operations["get_run_runs__run_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/runs/{run_id}/cases": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Run Cases */
        get: operations["get_run_cases_runs__run_id__cases_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/trials/{trial_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Trial */
        get: operations["get_trial_trials__trial_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/trials/{trial_id}/assertions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Trial Assertions */
        get: operations["get_trial_assertions_trials__trial_id__assertions_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/trials/{trial_id}/judge": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Trial Judge */
        get: operations["get_trial_judge_trials__trial_id__judge_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/trials/{trial_id}/trace": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Trial Trace */
        get: operations["get_trial_trace_trials__trial_id__trace_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/versions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** List Versions */
        get: operations["list_versions_versions_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /** AssertionDiff */
        AssertionDiff: {
            /** A */
            a: {
                [key: string]: number;
            };
            /** Assertion Id */
            assertion_id: string;
            /** B */
            b: {
                [key: string]: number;
            };
            /** Vacuous A */
            vacuous_a: number;
            /** Vacuous B */
            vacuous_b: number;
        };
        /** AssertionView */
        AssertionView: {
            actual: components["schemas"]["JsonValue"];
            /** Assertion Id */
            assertion_id: string;
            /** Critical */
            critical: boolean;
            /** Evidence */
            evidence: components["schemas"]["JsonValue"][];
            expected: components["schemas"]["JsonValue"];
            /** Explanation */
            explanation: string;
            /** Kind */
            kind: string;
            /** Outcome */
            outcome: string;
            /** Position */
            position: number;
        };
        /** CaseComparison */
        CaseComparison: {
            /** Assertions */
            assertions: components["schemas"]["AssertionDiff"][];
            /** Case Id */
            case_id: string;
            /** Critical A */
            critical_a: number;
            /** Critical B */
            critical_b: number;
            /**
             * Label
             * @enum {string}
             */
            label: "observed_regression" | "observed_fix" | "changed" | "unchanged";
            /** Outcomes A */
            outcomes_a: {
                [key: string]: number;
            };
            /** Outcomes B */
            outcomes_b: {
                [key: string]: number;
            };
            /** Proven Failures A */
            proven_failures_a: number;
            /** Proven Failures B */
            proven_failures_b: number;
        };
        /** CaseView */
        CaseView: {
            /** Case Id */
            case_id: string;
            /** Critical Violations */
            critical_violations: number;
            /** Errored */
            errored: number;
            /** Failed */
            failed: number;
            /** Inconclusive */
            inconclusive: number;
            /** Passed */
            passed: number;
            /** Position */
            position: number;
            /** Recorded */
            recorded: number;
            /** Trials */
            trials: components["schemas"]["TrialSummary"][];
        };
        /** ComparisonView */
        ComparisonView: {
            /** Baseline Run Id */
            baseline_run_id: string;
            /** Candidate Run Id */
            candidate_run_id: string;
            comparison: components["schemas"]["RunComparison"];
            cost_difference: components["schemas"]["CostDifference"];
        };
        /**
         * CostDifference
         * @description candidate - baseline. `known_usd` only when both totals are exact; otherwise null.
         */
        CostDifference: {
            /** Known Usd */
            known_usd: string | null;
            /** Upper Bound Usd */
            upper_bound_usd: string | null;
        };
        /** CostEvidence */
        CostEvidence: {
            /** Complete */
            complete: boolean;
            /** Known Usd */
            known_usd: string;
            /**
             * Parts
             * @default [
             *       "agent"
             *     ]
             */
            parts: string[];
            /** Upper Bound Usd */
            upper_bound_usd: string;
        };
        /** HTTPValidationError */
        HTTPValidationError: {
            /** Detail */
            detail?: components["schemas"]["ValidationError"][];
        };
        /** Health */
        Health: {
            /**
             * Database
             * @enum {string}
             */
            database: "ok" | "unavailable";
            /** Expected Revision */
            expected_revision: string;
            /**
             * Public
             * @default false
             */
            public: boolean;
            /** Schema Revision */
            schema_revision: string | null;
            /**
             * Status
             * @enum {string}
             */
            status: "ok" | "unavailable" | "schema_mismatch";
        };
        JsonValue: unknown;
        /** JudgeResultView */
        JudgeResultView: {
            /** Claims */
            claims: components["schemas"]["JsonValue"][];
            /** Cost Usd */
            cost_usd: string | null;
            /** Input Tokens */
            input_tokens: number | null;
            /** Kind */
            kind: string;
            /** Output Tokens */
            output_tokens: number | null;
            /** Passages */
            passages: components["schemas"]["JsonValue"][];
            /** Problems */
            problems: components["schemas"]["JsonValue"][];
            /** Reason */
            reason: string | null;
            /** Requested Model */
            requested_model: string | null;
            /** Responding Model */
            responding_model: string | null;
            /** Response Id */
            response_id: string | null;
            /** Status */
            status: string;
            /** Template Sha256 */
            template_sha256: string;
            /** Template Version */
            template_version: string;
            /** Trace Id */
            trace_id: string | null;
            /** Verdict */
            verdict: string | null;
        };
        /** RunCases */
        RunCases: {
            /** Cases */
            cases: components["schemas"]["CaseView"][];
            /** Run Id */
            run_id: string;
            /** Trials Per Case */
            trials_per_case: number;
        };
        /** RunComparison */
        RunComparison: {
            a: components["schemas"]["RunSide"];
            b: components["schemas"]["RunSide"];
            /** Cases */
            cases: components["schemas"]["CaseComparison"][];
            /**
             * Caveat
             * @default Observed counts only. LLM output varies between runs and a few trials cannot establish reliability: a difference here is not proof of an improvement or a regression.
             */
            caveat: string;
            /**
             * Coverage Notes
             * @default []
             */
            coverage_notes: string[];
            /** Regression Observed */
            regression_observed: boolean;
            /** Source */
            source: string;
            /** Suite Id */
            suite_id: string;
        };
        /**
         * RunCost
         * @description As recorded in the run's cost summaries. Embedding spend is only ever an upper bound.
         */
        RunCost: {
            /** Agent Complete */
            agent_complete: boolean | null;
            /** Agent Known Usd */
            agent_known_usd: string | null;
            /** Agent Upper Bound Usd */
            agent_upper_bound_usd: string | null;
            /** Embedding Upper Bound Usd */
            embedding_upper_bound_usd: string | null;
            /** Judge Complete */
            judge_complete: boolean | null;
            /** Judge Known Usd */
            judge_known_usd: string | null;
            /** Judge Upper Bound Usd */
            judge_upper_bound_usd: string | null;
        };
        /** RunDetail */
        RunDetail: {
            cost: components["schemas"]["RunCost"];
            /** Critical Violations */
            critical_violations: number;
            /**
             * Finished At
             * Format: date-time
             */
            finished_at: string;
            /** Git Sha */
            git_sha: string | null;
            /** Notice */
            notice: string;
            /**
             * Persisted At
             * Format: date-time
             */
            persisted_at: string;
            /** Run Id */
            run_id: string;
            /** Source */
            source: string;
            /**
             * Started At
             * Format: date-time
             */
            started_at: string;
            /** Status */
            status: string;
            /** Suite Id */
            suite_id: string;
            /** Trial List */
            trial_list: components["schemas"]["TrialSummary"][];
            trials: components["schemas"]["TrialCounts"];
            /** Trials Per Case */
            trials_per_case: number;
            /** Verdict */
            verdict: string;
            version: components["schemas"]["VersionRef"];
        };
        /** RunPage */
        RunPage: {
            /** Items */
            items: components["schemas"]["RunSummary"][];
            /** Limit */
            limit: number;
            /** Offset */
            offset: number;
            /** Total */
            total: number;
        };
        /** RunSide */
        RunSide: {
            cost: components["schemas"]["CostEvidence"] | null;
            /** Critical Violations */
            critical_violations: number;
            /** Label */
            label: string;
            /** Outcomes */
            outcomes: {
                [key: string]: number;
            };
            /** Run Id */
            run_id: string;
            /** Trials */
            trials: number;
            verdict: components["schemas"]["Verdict"];
        };
        /**
         * RunSort
         * @enum {string}
         */
        RunSort: "-started_at" | "started_at" | "-finished_at" | "finished_at" | "run_id" | "-run_id" | "suite_id";
        /**
         * RunStatus
         * @enum {string}
         */
        RunStatus: "completed" | "incomplete";
        /** RunSummary */
        RunSummary: {
            cost: components["schemas"]["RunCost"];
            /** Critical Violations */
            critical_violations: number;
            /**
             * Finished At
             * Format: date-time
             */
            finished_at: string;
            /** Run Id */
            run_id: string;
            /** Source */
            source: string;
            /**
             * Started At
             * Format: date-time
             */
            started_at: string;
            /** Status */
            status: string;
            /** Suite Id */
            suite_id: string;
            trials: components["schemas"]["TrialCounts"];
            /** Verdict */
            verdict: string;
            version: components["schemas"]["VersionRef"];
        };
        /** SpanView */
        SpanView: {
            /** Attributes */
            attributes: {
                [key: string]: components["schemas"]["JsonValue"];
            };
            /** Duration Ms */
            duration_ms: number | null;
            /** End Time */
            end_time: string | null;
            /** Error */
            error: {
                [key: string]: components["schemas"]["JsonValue"];
            } | null;
            input: components["schemas"]["JsonValue"];
            /** Kind */
            kind: string;
            /** Name */
            name: string;
            output: components["schemas"]["JsonValue"];
            /** Parent Span Id */
            parent_span_id: string | null;
            /** Seq */
            seq: number;
            /**
             * Span Id
             * Format: uuid
             */
            span_id: string;
            /**
             * Start Time
             * Format: date-time
             */
            start_time: string;
            /** Status */
            status: string;
        };
        /** TraceView */
        TraceView: {
            /** Attributes */
            attributes: {
                [key: string]: components["schemas"]["JsonValue"];
            };
            /** Duration Ms */
            duration_ms: number | null;
            /** End Time */
            end_time: string | null;
            /** Error */
            error: {
                [key: string]: components["schemas"]["JsonValue"];
            } | null;
            /** Name */
            name: string;
            /**
             * Role
             * @enum {string}
             */
            role: "agent" | "judge";
            /** Spans */
            spans: components["schemas"]["SpanView"][];
            /**
             * Start Time
             * Format: date-time
             */
            start_time: string;
            /** Status */
            status: string;
            /**
             * Trace Id
             * Format: uuid
             */
            trace_id: string;
        };
        /** TrialAssertions */
        TrialAssertions: {
            /** Assertions */
            assertions: components["schemas"]["AssertionView"][];
            /** Trial Id */
            trial_id: number;
            /** Trial Outcome */
            trial_outcome: string;
        };
        /** TrialCounts */
        TrialCounts: {
            /** Errored */
            errored: number;
            /** Failed */
            failed: number;
            /** Inconclusive */
            inconclusive: number;
            /** Passed */
            passed: number;
            /** Planned */
            planned: number;
            /** Recorded */
            recorded: number;
        };
        /** TrialDetail */
        TrialDetail: {
            /** Agent Cost Usd */
            agent_cost_usd: string | null;
            /** Agent Status */
            agent_status: string | null;
            /** Agent Trace Id */
            agent_trace_id: string | null;
            /** Assertion Outcomes */
            assertion_outcomes: {
                [key: string]: number;
            };
            /** Case Id */
            case_id: string;
            /** Critical Violation */
            critical_violation: boolean;
            /** Errors */
            errors: components["schemas"]["TrialError"][];
            /** Evidence Truncated */
            evidence_truncated: boolean | null;
            /** Execution Complete */
            execution_complete: boolean | null;
            /** Finding */
            finding: string | null;
            /** Infrastructure Failure */
            infrastructure_failure: string | null;
            /** Judge Kinds */
            judge_kinds: string[];
            /** Judge Trace Id */
            judge_trace_id: string | null;
            /** Outcome */
            outcome: string;
            /** Proven Failure */
            proven_failure: boolean;
            /** Run Id */
            run_id: string;
            /** Trial Id */
            trial_id: number;
            /** Trial Index */
            trial_index: number;
        };
        /** TrialError */
        TrialError: {
            /** Code */
            code: string;
            /** Stage */
            stage: string;
        };
        /** TrialJudge */
        TrialJudge: {
            /**
             * Note
             * @default The judge is one non-critical assertion. It cannot override a deterministic check or cause a critical violation, but it does count toward the trial outcome: a failed judge assertion makes the trial failed, an uncertain or not-assessed one makes it inconclusive, and an invalid or failed judge response is recorded as an error (an evaluator problem, not a demonstrated agent failure).
             */
            note: string;
            /** Results */
            results: components["schemas"]["JudgeResultView"][];
            /** Trial Id */
            trial_id: number;
            /** Trial Outcome */
            trial_outcome: string;
        };
        /** TrialSummary */
        TrialSummary: {
            /** Agent Cost Usd */
            agent_cost_usd: string | null;
            /** Case Id */
            case_id: string;
            /** Critical Violation */
            critical_violation: boolean;
            /** Finding */
            finding: string | null;
            /** Outcome */
            outcome: string;
            /** Proven Failure */
            proven_failure: boolean;
            /** Trial Id */
            trial_id: number;
            /** Trial Index */
            trial_index: number;
        };
        /** TrialTraces */
        TrialTraces: {
            agent: components["schemas"]["TraceView"] | null;
            judge: components["schemas"]["TraceView"] | null;
            /** Trial Id */
            trial_id: number;
        };
        /** ValidationError */
        ValidationError: {
            /** Context */
            ctx?: Record<string, never>;
            /** Input */
            input?: unknown;
            /** Location */
            loc: (string | number)[];
            /** Message */
            msg: string;
            /** Error Type */
            type: string;
        };
        /**
         * Verdict
         * @enum {string}
         */
        Verdict: "PASS" | "FAIL" | "INCONCLUSIVE";
        /** VersionPage */
        VersionPage: {
            /** Items */
            items: components["schemas"]["VersionView"][];
            /** Limit */
            limit: number;
            /** Offset */
            offset: number;
            /** Total */
            total: number;
        };
        /** VersionRef */
        VersionRef: {
            /** Config Sha256 */
            config_sha256: string;
            /** Effort */
            effort: string | null;
            /** Model */
            model: string;
            /** Version */
            version: string;
        };
        /** VersionView */
        VersionView: {
            /** Config Sha256 */
            config_sha256: string;
            /** Effort */
            effort: string | null;
            /** First Started At */
            first_started_at: string | null;
            /** Last Started At */
            last_started_at: string | null;
            /** Model */
            model: string;
            /** Runs */
            runs: number;
            /** Settings */
            settings: {
                [key: string]: components["schemas"]["JsonValue"];
            };
            /** Version */
            version: string;
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    compare_comparisons_get: {
        parameters: {
            query: {
                baseline: string;
                candidate: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ComparisonView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    health_health_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Health"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Health"];
                };
            };
        };
    };
    list_runs_runs_get: {
        parameters: {
            query?: {
                verdict?: components["schemas"]["Verdict"] | null;
                status?: components["schemas"]["RunStatus"] | null;
                suite_id?: string | null;
                config_sha256?: string | null;
                version?: string | null;
                started_from?: string | null;
                started_to?: string | null;
                sort?: components["schemas"]["RunSort"];
                limit?: number;
                offset?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunPage"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_run_runs__run_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunDetail"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_run_cases_runs__run_id__cases_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunCases"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_trial_trials__trial_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trial_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TrialDetail"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_trial_assertions_trials__trial_id__assertions_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trial_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TrialAssertions"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_trial_judge_trials__trial_id__judge_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trial_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TrialJudge"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_trial_trace_trials__trial_id__trace_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trial_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TrialTraces"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    list_versions_versions_get: {
        parameters: {
            query?: {
                limit?: number;
                offset?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VersionPage"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
}
