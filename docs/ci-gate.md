# AgentTrace CI regression gate: operator guide

How to approve a baseline, supply candidate evidence, read the results and recover from failures. Design and guarantees: [architecture §5.10–5.11](architecture.md).

## 1. What the gate is, and what it is not

- **It compares saved evidence.** On every pull request, `.github/workflows/agent-gate.yml` compares a candidate run directory that the PR commits under `evidence/candidates/` with the **approved baseline** named by the **base commit's** `.agenttrace/baselines.toml`.
- **It never runs the agent and never calls a provider.** There are no secrets in the workflow. Producing evidence is a separate, paid, manually authorized step (the live CLI), done on a developer machine.
- **It checks consistency, not authenticity.** It verifies the evidence files against each other, the pinned baseline digest, the candidate's recorded configuration and commit, and its git lineage. It cannot prove that a provider really produced the evidence: offline JSON can be fabricated.
- **It runs only trusted code.** All code comes from the PR's base commit. The PR checkout is read as data, including its version files.

> **A green `agent-regression-gate` check does not by itself mean a regression evaluation happened.** While no baseline is approved (bootstrap), and for PRs that need no evidence, the job succeeds with **Result: NOT EVALUATED**. Always read the result in the step summary or in `status.json`.

### Current state of this repository

| Milestone | State |
|---|---|
| Workflow installed on `main` | yes (M5.3) |
| Workflow verified on GitHub | yes: draft PR #1 ran it and reported `NOT_EVALUATED`, state `inactive`, exit 0 |
| Approved baseline configured | **yes, smoke-level**: suite `shopdesk-rag`, run `run-20261214t120914z-38028e82` (1 RAG case x 1 trial, PASS), a sanitized public copy (provider thinking signatures removed), digest `a33f79b5...ddc3` |
| Regression gate actually evaluated on GitHub | **yes, once**: draft PR #2 (not to be merged) supplied a real candidate and the gate reported `INCONCLUSIVE`, exit 2, `gate_evaluated = true`, reason `CANDIDATE_TRIALS_ERRORED` ([run](https://github.com/mantramehta/agenttrace-ai/actions/runs/49964918795)). Every other PR is `not_required` / NOT_EVALUATED |
| Required check / branch protection | **not configured** |
| Code-owner review enforced | **no**: `.github/CODEOWNERS` only *requests* reviews until branch protection requires them |

### Smoke-level evaluation is not comprehensive regression testing

A gate decision is only as broad as the baseline it compares against. Read it as "no blocking difference **on these cases and trials**", never as "the agent is safe".

- **Coverage is the baseline's coverage.** A baseline of one case and one trial can only detect a change in that one trial. Any other behaviour is untested. The guide's example baseline (`shopdesk-rag`, 1 case x 1 trial) is a **smoke-level** baseline: it demonstrates that the gate works end to end, nothing more.
- **A few trials cannot establish reliability.** LLM output varies run to run, so an observed difference is not proof of a regression and a clean result is not proof of an improvement or of safety.
- **A comprehensive regression suite** needs every case you care about, several trials per case, an evaluation (assertions and judge) that is not routinely inconclusive, and re-approved baselines when the evaluation changes. None of this is provided by default.
- **Judge results need review, not trust.** The judge is one non-critical assertion: it counts toward a trial's outcome, but a judge-only failure never counts as a proven failure of a business rule, and under the default policy more judge-only failures than the baseline make the result INCONCLUSIVE for human review. An invalid judge response makes the trial errored (draft PR #2 is an example).

## 2. Results

| Result | Exit | Meaning | What to do |
|---|---|---|---|
| `PASS` | 0 | Evaluated: the candidate was compared with the approved baseline and no blocking rule fired. | Review as usual. Counts from a few trials are observations, not statistics. |
| `REGRESSION` | 1 | Evaluated: a candidate critical violation, or more trials with a failed deterministic assertion than the baseline (or, with `judge_failures = "block"`, more judge-only failures). | Fix the agent, or argue the case in review. The gate never overrides itself. |
| `INCONCLUSIVE` | 2 | Evaluated, but the evidence cannot support a decision: errored, inconclusive or missing trials, or more judge-only failures (default `review`). | Re-run with fixed infrastructure, or have a human review the judge findings. |
| `ERROR` | 3 | Inputs not usable: missing or invalid evidence, a corrupt baseline, a lineage or identity mismatch, an incompatible comparison. | See the "Workflow findings" or "Gate reasons" codes and [section 6](#6-recovering-from-failures). |
| `NOT_EVALUATED` | 0 | Nothing was compared: no approved baseline on the base commit (`inactive`), or the PR changes no evidence-required path and supplies no evidence (`not_required`). | Nothing. This is **not** a pass. |

## 3. Reading the GitHub output

- **The check:** red means exit 1, 2 or 3; green means PASS **or** NOT_EVALUATED.
- **The step summary** (the run page, job `agent-regression-gate`) opens with the **Result** line. A stage table follows: workflow installed, baseline configured, candidate supplied, gate evaluated, required check.
  - **Workflow findings** are setup, path and lineage codes such as `CANDIDATE_REQUIRED` or `CHANGES_AFTER_EVALUATED_COMMIT`.
  - **Gate reasons** are the M5.2 policy codes for an evaluated suite, such as `DETERMINISTIC_FAILURES_INCREASED` or `JUDGE_INSTRUMENT_DIFFERS`.
- **The artifact `agent-gate-reports`** (14 days) contains:
  - `status.json`: `state`, `result`, `gate_evaluated`, `exit_code`, the base and head SHAs, every reason.
  - `summary.md`: the same text as the step summary.
  - `gate-report-<suite>.json`: one per evaluated suite, with identities, file digests, per-case counts, the comparison and costs.

  These hold ids, hashes, counts and fixed text only: no prompts, traces or answers. Download with `gh run download <run id> -n agent-gate-reports`.

## 4. Supplying candidate evidence (developer)

Once a suite is approved, a PR that changes any `evidence_required_paths` entry must supply one candidate per configured suite.

1. Commit the agent change. The working tree must be clean, because the live CLI refuses otherwise. The commit you evaluate is the commit G recorded in the run.
2. Run the live evaluation with **exactly** the baseline's suite, cases and trials per case, using the version file named by the pointer. This is paid. Run the plan step first; it is free, reads no key and makes no call. Then repeat the command with the printed `--authorize` code:
   ```bash
   uv run python -m shopdesk.evaluation.live_cli --version src/shopdesk/versions/v3.toml \
     --suite shopdesk-rag --case <id> [--case <id> ...] --trials <n> --max-cost-usd <cap>
   ```
3. Copy the run directory unchanged and commit it **alone**:
   ```bash
   mkdir -p evidence/candidates
   cp -r runs/live/<run id> evidence/candidates/<run id>
   git add evidence/candidates/<run id> && git commit -m "evidence: candidate <run id>"
   ```
4. Push. Nothing but files under `evidence/candidates/<run id>/` may change after G: no code, docs or merges from `main`. If you need any of those, make them first, then re-evaluate.

## 5. Approving a baseline (owner)

A baseline is reviewed evidence that defines "no regression". It is approved by merging a PR that adds it and points to it. Until that PR is merged, its own gate run is `NOT_EVALUATED` (its base has no suite), so the review is the approval.

**Choose a run.** It must be:
- `completed`, with no errored trials and no critical violation. The gate refuses anything else.
- Recorded with the **current** configuration identity, judge template and assertion definitions. Otherwise every candidate is `JUDGE_INSTRUMENT_DIFFERS`, `ASSERTION_DEFINITIONS_DIFFER` or a config mismatch.
- Not dominated by inconclusive trials. Candidate handling is strict, so a suite that is routinely inconclusive makes every PR `INCONCLUSIVE`.
- Fictional, sanitized data only. Scan it for keys, local paths and personal data before committing.

**Procedure.**
```bash
git switch -c baseline/<suite>-<version> main
mkdir -p evidence/baselines/<suite>
cp -r runs/live/<run id> evidence/baselines/<suite>/<run id>
uv run python -m agenttrace.persistence.cli evidence/baselines/<suite>/<run id> --validate-only
uv run python -m agenttrace.gate.cli digest evidence/baselines/<suite>/<run id>   # pin this value
```
Add the suite to `.agenttrace/baselines.toml`:
```toml
[suites.<suite>]
version_file = "src/shopdesk/versions/<version>.toml"   # the version PRs must be evaluated with
baseline_dir = "evidence/baselines/<suite>/<run id>"
baseline_tree_sha256 = "<digest printed above>"
judge_failures = "review"                                 # or "block"
```
Commit both. Then preview what every later PR will see. The gate run as if this branch were the base validates the baseline and its digest, and must report `not_required`:
```bash
git worktree add --detach ../after HEAD
uv run python -m shopdesk.versions.identity --root ../after --versions-dir src/shopdesk/versions > ../ids.json
uv run python -m agenttrace.gate.pr --trusted ../after --candidate ../after \
  --base-sha "$(git rev-parse HEAD)" --head-sha "$(git rev-parse HEAD)" \
  --config-identities ../ids.json --out-dir ../preview
cat ../preview/summary.md      # expect: NOT EVALUATED (no candidate evidence required by this PR)
git worktree remove ../after
```

**Reviewing a baseline PR (checklist).**
- [ ] The PR changes only `.agenttrace/baselines.toml` and one new `evidence/baselines/<suite>/<run id>/`.
- [ ] The run's manifest names the commit, version and configuration you intend. `config_sha256` equals the identity of `version_file` (from the `shopdesk.versions.identity` output).
- [ ] The run is `completed` with no errored trials or critical violations. Its inconclusive and judge results are understood.
- [ ] The pinned digest equals `gate.cli digest` on a fresh clone of the PR head.
- [ ] No secrets, local paths or personal data in the evidence.
- [ ] The preview reports `not_required` with no `BASELINE_INVALID` or `BASELINE_DIGEST_MISMATCH`.

**Updating a baseline** is the same procedure: a new run directory and a new pointer entry. Never edit an approved directory in place; its digest would no longer match, and every PR would fail closed with `BASELINE_DIGEST_MISMATCH`.

## 6. Recovering from failures

| Code | Cause | Fix |
|---|---|---|
| `CANDIDATE_REQUIRED` | The PR changes an evidence-required path but supplies no candidate. | Evaluate and commit a candidate ([section 4](#4-supplying-candidate-evidence-developer)). |
| `CHANGES_AFTER_EVALUATED_COMMIT` | Something other than candidate evidence changed after G (code, docs, a merge of `main`). | Re-evaluate at the current code, or move those changes before G. |
| `CANDIDATE_COMMIT_NOT_IN_PR_HISTORY` / `CANDIDATE_COMMIT_UNKNOWN` | Rebased, squashed or force-pushed after evaluation. | Re-evaluate on the final history. |
| `BASE_CHANGED_GATED_PATHS` | `main` changed evidence-required paths since the PR branched. | Merge or rebase `main`, then re-evaluate. |
| `CANDIDATE_CONFIG_MISMATCH` | The candidate was evaluated with a different version file or prompt than the PR now contains, or the wrong version. | Evaluate with the pointer's `version_file` at the PR's final content. |
| `CONFIG_IDENTITY_UNAVAILABLE` | The base commit's helper cannot load the PR's version file. This happens when a PR changes the version schema, loader or judge template. | Land the identity change first, through review, then approve a new baseline. |
| `JUDGE_INSTRUMENT_DIFFERS`, `ASSERTION_DEFINITIONS_DIFFER`, `NOT_COMPARABLE` | The evaluation itself changed (judge settings or template, assertion criticality, suite, cases or trials). | Approve a new baseline recorded with the new evaluation; never compare across instruments. |
| `BASELINE_INVALID` / `BASELINE_DIGEST_MISMATCH` | The approved baseline on `main` is missing, corrupt or edited. **Every PR fails.** | Restore the approved files, or approve a new baseline. |
| `REUSED_EVIDENCE` / `SAME_RUN` | The candidate shares trace or provider ids with the baseline. | Supply a separate, newly recorded run (the gate can detect reused ids, not prove a run is real). |

## 7. Required checks and code-owner review

The gate blocks merging only if `agent-regression-gate` is a **required status check** on `main`. CODEOWNERS routes the files that decide trust (workflows, pointer, evidence, gate and evaluation code). It **enforces nothing** unless branch protection or a ruleset also requires code-owner review, and an owner other than the PR author exists. With a single owner, the owner's own PRs cannot be approved by a code owner.

Neither is configured in this repository. Recommended order:
1. Approve a baseline.
2. Confirm on a real PR that the gate evaluates it (done: draft PR #2, INCONCLUSIVE).
3. Make `agent-regression-gate` required.
4. Require code-owner review once there is a second reviewer.

Remember that a `pull_request` run uses the workflow file from the PR itself, so a PR can edit or delete the gate. Only review protects against that.

## 8. Using AgentTrace in another repository

See [`examples/agent-gate.external.yml`](examples/agent-gate.external.yml) for a workflow sketch with the same trust model. Be clear about what it takes:

- **An adapter that writes AgentTrace run directories.** The gate reads, and fully cross-validates, this layout ([architecture §5.3](architecture.md)):
  - `manifest.json`, with the plan: suite, cases, trials, version, `config_sha256`, model and `git_sha`.
  - The `RunResult` file `<source>-<suite>-<run id>.json`.
  - `cost.json`, a `CostSummary`.
  - `trials/<case>--t<i>.json`, holding the evaluation, the trace and the cost records.

  `agenttrace` provides the models and writers (`RunResult`, `write_run_result`, `write_sanitized_json`, `CostMeter`, the runner and the tracer). The manifest and trial-record writer is **ShopDesk's** live CLI, so another agent needs its own runner producing the same files. There is no packaged adapter.
- **An identity helper in their trusted base code.** It reads PR version files as data and prints `{"identity_version": 1, "identities": {"<version file>": {"config_sha256": "<64 hex>"}}, "errors": {}}`. The hash must be exactly what their adapter records as `config_sha256`.
- **A pinned AgentTrace version.** AgentTrace is not published on PyPI; the example installs it from a pinned git commit.
- **What the PR workflow does not do.** It never runs their agent or calls a provider; evidence is produced and committed by the developer. Provider authenticity is not cryptographically guaranteed.

## 9. Limits

- Offline evidence is not proof of execution.
- A PR that changes how identities are computed cannot be gated by its own evidence.
- The gate is only as protected as the workflow file and the review of it.
- Decisions apply a fixed policy to observed counts from few trials; they are not statistical conclusions.
