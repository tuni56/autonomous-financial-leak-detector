# AFLD: Project Context

Written 2026-12-13 so that anyone (or any future session) can pick up the work without the chat history.
Read this first, then `RUNBOOK.md` for deploy and run steps.

## 1. Goal

The CFO demo has one purpose: capture the attention of CFOs in order to raise funds.
The original demo worked, but it did not show how Bedrock analyzes the data, and it did not show how much money a company can recover. The dashboard has to look professional and realistic.

## 2. How the system works

Per transaction, the Lambda (`src/lambdas/leak_detector_handler.py`) does this:

1. **Deterministic checks** decide status, category and recoverable amount. They are the source of truth. The first check that produces a verdict stops the chain:
   cold-start validation (new accounts only), duplicate detection, contract rate check, unbilled revenue check, zombie subscription check.
2. **Amazon Bedrock** (default `us.anthropic.claude-sonnet-4-6`, Converse API, temperature 0, 400 max tokens) writes only the "why" and the recommended action. It cannot change the verdict.
3. **Output validation.** The JSON must parse. For cold-start accounts, an action that contains blocking words (block, hold, withhold, freeze, suspend, reject, deny...) is replaced by the deterministic action. If the model call or parsing fails, the deterministic text is used.
4. The report is saved to S3 (`reports/leak_report_<timestamp>.json`) and returned.

Design principle worth repeating to investors: rules decide, the model explains, nothing is hallucinated into the numbers.

Infrastructure is in `terraform/` (S3 bucket, Lambda Python 3.12, least-privilege IAM role, CloudWatch log group, 7 resources, `us-east-1`). The Lambda is packaged from the single file `leak_detector_handler.py`; boto3 comes from the runtime.

The dashboard is `scripts/leak_demo.py` (Streamlit). It shows **AWS Live** when it finds Terraform outputs or the env vars `AFLD_BUCKET`, `AFLD_FUNCTION`, `AFLD_REGION`, and **Local mode** otherwise. Local mode runs the same engine with Bedrock disabled.

## 3. Demo data (synthetic)

| Record | Scenario | Result | Recoverable |
|--------|----------|--------|-------------|
| TXN-001 | Duplicate invoice, CloudHost Pro | LEAK / DUPLICATE_BILLING | $4,850 |
| TXN-002 | 10% discount not applied, NimbusDesk, 500 units, 3 months | LEAK / CONTRACT_CREEP | $1,000 |
| TXN-003 | Service completed, never invoiced, Orion Retail | LEAK / UNBILLED_REVENUE | $12,400 |
| TXN-004 | Zombie license, SaaSTools, 0 users, no cost center | LEAK / ZOMBIE_SUBSCRIPTION | $1,200 |
| TXN-005 | Two partial deliveries, SupplyMax (control case) | VALID | $0 |
| TXN-006 | New account, unagreed implementation surcharge, Aurora Foods | REVIEW_REQUIRED / COLD_START_DISCREPANCY | $450 (excluded from totals) |

Files: `data/demo_transactions.json`, `data/contracts_reference.json`.

## 4. Work done in this session

### 4.1 Audit trace (shows what the pipeline really does)

Reasoning: Bedrock only writes explanation text, so there is little "AI thinking" to show. We chose not to fake an animated reasoning view, because a technical reviewer reading the code would find out. Instead the demo exposes the real, recorded pipeline.

- Each result in the Lambda response now has a `trace`:
  - the five rule checks in order, with outcome (FINDING, NO_FINDING, CLEARED_AS_VALID, SKIPPED, NOT_RUN), evidence, data sources and timing;
  - the Bedrock call: model, latency, input and output tokens, stop reason, prompt, raw response;
  - the output validation: JSON validity and whether the cold-start guardrail fired;
  - total time per record.
- The dashboard center column is a six-stage timeline: Ingest, Deterministic checks, Verdict, Bedrock, Output validation, Alert delivered. The prompt and raw model response are in expanders. Selecting another record on the left switches the trace.
- Only the first matching rule runs, so later checks show "NOT NEEDED". This is deliberate and accurate.
- Rule timings are fractions of a millisecond. Model latency (about 1 to 3 seconds, to be confirmed in a live run) dominates.

### 4.2 CFO money view

The Lambda computes `summary.financial_impact` (so the dashboard and the saved S3 report agree). Per result it also adds `recurrence` ("monthly" or "one_time") and `annualized_usd`.

- Recurring categories: CONTRACT_CREEP and ZOMBIE_SUBSCRIPTION. Duplicates and unbilled revenue are one-time.
- The current month of a recurring leak is inside the 12-month figure, not added twice.
- Items under review are excluded from every total.

| Figure | Value | Build |
|--------|-------|-------|
| Flagged by rules (hero) | $19,450 | Four leaks, before reviewer approval |
| One-time | $17,250 | $4,850 + $12,400 |
| Recurring per month | $2,200 | $1,000 + $1,200 |
| Recurring, annualized | $26,400 | $2,200 x 12 |
| 12-month impact | $43,650 | $17,250 + $26,400 |
| Under review (excluded) | $450 | TXN-006 |

The dashboard shows a hero number (now labelled "Flagged by rules", see 4.5), three cards (12-month impact, recurring annualized, awaiting review), a stacked bar chart by leak type, and a footnote with the assumption and "Synthetic demo data".

### 4.3 Documentation fixes

- `README.md` now says Claude Sonnet 4.6 and that rules decide while the model explains (it said Claude 3.5 Sonnet, which did not match Terraform).
- `RUNBOOK.md` has the figures table above.

### 4.4 Other changes

- Typo fix in evidence key: `unpacted_fee` is now `unagreed_fee`.
- New imports in the dashboard: `html`, `plotly.graph_objects` (plotly is already in `pyproject.toml`).

### 4.5 Review queue (added 2026-12-15)

Prompted by AI Lounge comments: keep a person as approver, keep flagged, confirmed and recovered amounts separate, give each flag a receipt, and save disagreements.

- `scripts/review_ledger.py`: append-only JSON Lines ledger (`data/review_log.jsonl`, git-ignored). State is replayed from events, so a re-decision never erases an earlier one.
- Each flag (every record not VALID, 5 of 6) has a receipt: rule fired, records compared, data sources, evidence, text source and model.
- Decisions: approve, adjust amount, reject. Adjust and reject need a reason code ("Other" needs a note). Reviewer name is required.
- Recovered cash can only be recorded against a confirmed flag and cannot exceed the confirmed amount.
- Dashboard: four cards (flagged, confirmed, recovered, reviewer-disagreement rate), a review queue, and a list of overrides grouped by rule and reason.
- Hero label changed from "Recoverable now" to "Flagged by rules". The hero shows $19,450 (four leaks); the flagged card shows $19,900 because it also includes the $450 under review. Intentional (decided 2026-12-15): do not change it.
- Tests: `tests/test_review_ledger.py` (9 passing). Headless Streamlit run in local mode passed. No browser check and no live AWS run.
- Demo-grade only: local file, free-text reviewer. Production needs a database table and identity-backed reviewers. The Lambda is unchanged.

### 4.6 Scale test, live run and rule fix (added 2026-12-15)

- **100-record synthetic set** (`scripts/make_synthetic.py`, output in `data/synthetic_100/`, seeded). Includes an `answer_key.json` that never reaches the model. 32 leaks ($201,055.86), 4 review, 64 valid (28 are near-misses that must stay VALID, 5 leaks are hard duplicates).
- **Lambda:** Bedrock calls now run on 8 threads (`BEDROCK_WORKERS`) with adaptive retries; result order is preserved and results are identical to a serial run. Timeout default raised from 120 to 300 s. The handler accepts optional `transactions_key` and `contracts_key` in the event, limited to `data/`.
- **Duplicate rule:** matches vendors after dropping legal suffixes (Inc, LLC, Ltd...) and allows a $0.05 amount difference (contract can override with `duplicate_amount_tolerance_usd`). Evidence records `vendor_match` and `amount_diff_usd`. Reason: with exact matching the engine missed 5 hard duplicates ($23,885), and Bedrock's text on them said "no duplicate", contradicting the answer key.
- **Dashboard:** dataset selector (demo or 100 synthetic), 20-per-page pagination on the record picker, alerts and review queue, All/Pending/Decided queue filter, one review log per dataset, reviewer name in the sidebar with an inline prompt.
- **Live results** (deployed, run, destroyed on 2026-12-15): see RUNBOOK section 4. 6 records: 6/6 Bedrock, 2.6 s. 100 records: 100/100 Bedrock, 0 errors, 62 to 66 s, 5/5 hard duplicates after the fix, 0 false positives, live verdicts identical to the deterministic engine.
- **Tests:** 17 passing (`tests/test_review_ledger.py` 9, `tests/test_duplicate_rule.py` 8).
- **Real data attempt:** `data/SF Service Agreement.csv` (210 service agreements, no invoices, rates or usage) cannot drive the current rules. It is git-ignored. The demo still has not run on real invoice data.

## 5. Files changed

| File | Change |
|------|--------|
| `src/lambdas/leak_detector_handler.py` | Trace, Bedrock metrics, `financial_impact`, `recurrence`, `annualized_usd`, parallel Bedrock calls, dataset keys, tolerant duplicate rule |
| `scripts/leak_demo.py` | Trace timeline, CFO impact panel, CSS, review queue, dataset selector, pagination |
| `README.md` | Model name and design note |
| `RUNBOOK.md` | Figures table, redeploy and destroy commands, datasets, measured results |
| `scripts/review_ledger.py` | New: review ledger, receipts, funnel |
| `scripts/make_synthetic.py` | New: 100-record synthetic generator |
| `data/synthetic_100/` | New: synthetic transactions, contracts, answer key |
| `tests/test_review_ledger.py` | New: 9 tests |
| `tests/test_duplicate_rule.py` | New: 8 tests for the duplicate rule |
| `terraform/variables.tf` | Lambda timeout default 120 to 300 |
| `run_demo.sh` | No client read timeout on invoke |
| `.gitignore` | Ignores `data/review_log.jsonl` |
| `CONTEXT.md` | This file |

Nothing is committed. The repo had other uncommitted changes before this work (`.env`, `infra/main.tf`, `main.py`, `src/agents/bedrock_agent.py`, `src/mcp/mcp_tools.py`, and the top-level `README.md` shown as deleted in the parent directory's git status). Review `git status` before committing so unrelated changes are not mixed in.

Pre-change backups were written to `/tmp` (`leak_detector_handler.py.bak`, `leak_demo.py.bak`, `handler_v2.bak`, `demo_v2.bak`). `/tmp` is cleared on reboot, so use git if you need to revert.

## 6. Verification status

Done:
- Both Python files compile.
- The engine run in local mode reproduces the expected verdicts and the figures above.
- Headless Streamlit tests (`streamlit.testing`) in local mode: no exceptions on load or after the audit; TXN-001, 005 and 006 traces render; the impact figures appear on the page.

Update 2026-12-15: the stack was deployed, run live (6 and 100 records) and destroyed. Token and latency fields from the Converse response work. The AWS Live dashboard path works.

Still not done:
- **The stack is destroyed.** `terraform -chdir=terraform apply` recreates it (RUNBOOK section 1). Do the full dry run in step 7 below on the day you present.
- **No visual check in a browser.** Layout and colors have only been checked for rendering errors.
- **Full recovery, then Reset** in the real app has not been clicked by hand (the headless harness crashes on it for a reason unrelated to the app).
- **Slow Bedrock outliers** (18 to 24 s in the Lambda for single records) are unexplained.

## 7. Before presenting

1. `terraform -chdir=terraform apply`
2. `uv run streamlit run scripts/leak_demo.py` and confirm the header says **AWS Live**.
3. Do a full dry run. Check that every record shows `text source: bedrock` (or `bedrock+guard` for TXN-006), not `deterministic_fallback`.
4. Look at the page in the browser you will present from, at the screen resolution you will use.

## 8. Talking points and honest caveats

- TXN-005 shows precision: the same pattern as TXN-001 is cleared because delivery notes differ and the PO allows partial deliveries.
- TXN-006 shows cold-start handling: no history, so the agent checks the signed contract and a cohort benchmark, flags the $450 for human review and does not block the customer.
- Say out loud: the data is synthetic; the annualized figure assumes volume and price stay the same; six records show how the logic works, not what AFLD would find in a real ledger.
- The trace shows the full prompt and transaction data. That is fine for synthetic data; do not show real customer data this way.

## 9. Open items and ideas

- **"Your numbers" input** (proposed, not built): the CFO enters annual invoice volume and an assumed leakage rate and gets a clearly labelled estimate. For fundraising, a pilot on a sample of the prospect's own invoices is a stronger pitch than any synthetic total.
- **Option B** (not started): let Bedrock investigate with tool use (`get_contract`, `find_related_documents`, `get_cohort_stats`) and have the rules verify its conclusion. More impressive, but it adds latency, cost and variance to a live demo.
- Open questions: is the demo live, recorded or a deck? Should the old stack (`infra/`, `scripts/demo_live.py`, `lambda_package/`, about 40 MB of vendored packages) be cleaned up? `RUNBOOK.md` says it is in git history and not used by this demo.
- `.env` is modified and `infra/` holds Terraform state and a 40 MB zip. Check that no secrets or state files get committed.
