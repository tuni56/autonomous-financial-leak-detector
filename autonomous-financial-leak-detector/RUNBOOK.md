# AFLD - CFO Demo Runbook

Deploy, run and destroy the financial leak detection demo. Everything is in `us-east-1` and costs cents per run.

> The previous runbook (fraud detection stack in `us-east-2`, `infra/` and `scripts/demo_live.py`) is in git history. This demo does not use it.

---

## Prerequisites

- AWS credentials with access to S3, Lambda, IAM, CloudWatch Logs and Bedrock (`aws sts get-caller-identity` must work)
- Terraform >= 1.5
- `uv` (for the dashboard and the tests)
- Bedrock access to the model set in `bedrock_model_id` (default: `us.anthropic.claude-sonnet-4-6`). Check it with:
  ```bash
  aws bedrock list-inference-profiles --region us-east-1 \
    --query "inferenceProfileSummaries[?inferenceProfileId=='us.anthropic.claude-sonnet-4-6'].status"
  ```

---

## 1. Deploy (and redeploy)

Run everything from the repo root (`~/autonomous-financial-leak-detector`).

```bash
# First time only (downloads providers)
terraform -chdir=terraform init

# Preview. Creates nothing. Expect "Plan: 7 to add, 0 to change, 0 to destroy."
terraform -chdir=terraform plan

# Create the stack
terraform -chdir=terraform apply
```

`apply` creates 7 resources: S3 bucket (`force_destroy = true`), Lambda (Python 3.12, 512 MB, 300 s timeout), IAM role with least privilege, CloudWatch log group (1 day retention), public access block, and a random suffix.

Names change on every fresh deploy because of the random suffix (for example `afld-demo-07447fe4-data`). Do not hard-code them. Read them back with:

```bash
terraform -chdir=terraform output                      # all outputs
terraform -chdir=terraform output -raw s3_bucket_name
terraform -chdir=terraform output -raw lambda_function_name
```

**Redeploy after destroy:** run `apply` again. The dashboard finds the new names by itself through `terraform output`.

**Redeploy after a code change** (for example `src/lambdas/leak_detector_handler.py`): run `apply` again. Terraform detects the new file hash and updates only the Lambda ("1 changed"). The bucket and its data stay.

Options:
```bash
terraform -chdir=terraform apply -var 'bedrock_model_id=<id>'      # another model
terraform -chdir=terraform apply -var 'lambda_timeout_seconds=600' # longer timeout
```

---

## 2. Run the demo

### Option A: Dashboard (recommended)

```bash
uv run streamlit run scripts/leak_demo.py --server.port 8502
```

Open http://localhost:8502. Use a port that is free (`ss -ltn | grep 850`). The header shows **AWS Live** when it finds the Terraform outputs and working credentials, or **Local mode** otherwise (same rules, no Bedrock text, no AWS calls).

In the left sidebar:
1. **Dataset**: the 6 demo records, or the synthetic stress test (100 records). Switching clears the current results.
2. **Reviewer**: type your name. It is required to record any decision.

Click **Run full audit**. Then use the **Review queue** below the alerts: approve, adjust or reject each flag, and record cash received. Lists show 20 items per page. The queue has an All / Pending / Decided filter.

Decisions are appended to a review log per dataset (git-ignored):
- demo: `data/review_log.jsonl`
- synthetic: `data/synthetic_100/review_log.jsonl`

**Reset demo decisions** clears the log of the dataset on screen. Click it before presenting.

### Option B: Terminal

```bash
./run_demo.sh
```

Uploads the 6 demo records, invokes the Lambda and prints the executive summary. The exact command with your bucket and function names is in `terraform -chdir=terraform output run_demo_command`.

### Option C: Invoke the Lambda directly with another dataset

```bash
B=$(terraform -chdir=terraform output -raw s3_bucket_name)
F=$(terraform -chdir=terraform output -raw lambda_function_name)
aws s3 cp data/synthetic_100/transactions.json s3://$B/data/synthetic_100/transactions.json
aws s3 cp data/synthetic_100/contracts.json    s3://$B/data/synthetic_100/contracts.json
echo '{"transactions_key":"data/synthetic_100/transactions.json","contracts_key":"data/synthetic_100/contracts.json"}' > /tmp/payload.json
aws lambda invoke --function-name $F --region us-east-1 --cli-read-timeout 0 \
  --cli-binary-format raw-in-base64-out --payload file:///tmp/payload.json /tmp/out.json
```

The keys must start with `data/`. Anything else is rejected.

---

## 3. What the audience sees

### Demo scenarios (6 records)

| Record | Scenario | Status | Flagged |
|--------|----------|--------|---------|
| TXN-001 | Duplicate invoice, same vendor and net amount, 3 days apart | LEAK_DETECTED / DUPLICATE_BILLING | $4,850 |
| TXN-002 | Agreed 10% discount not applied, 500 units, repeated 3 months | LEAK_DETECTED / CONTRACT_CREEP | $1,000 |
| TXN-003 | Service completed, never invoiced | LEAK_DETECTED / UNBILLED_REVENUE | $12,400 |
| TXN-004 | License with 0 active users and no cost center | LEAK_DETECTED / ZOMBIE_SUBSCRIPTION | $1,200 |
| TXN-005 | Two equal payments, same day, different delivery notes | VALID / NONE | $0 |
| TXN-006 | Account created 4 days ago, unagreed implementation surcharge | REVIEW_REQUIRED / COLD_START_DISCREPANCY | $450 (not in the hero total) |

**Flagged by the rules: $19,450** (four leaks). It becomes confirmed only after a reviewer approves each flag, and recovered only when cash is received. The "Flagged by rules" card in the funnel shows $19,900 because it also includes the $450 under review. This difference is intentional.

CFO impact panel (computed in the Lambda, in the S3 report under `summary.financial_impact`):

| Figure | Value | How it is built |
|--------|-------|-----------------|
| Flagged by rules (hero) | $19,450 | Four leaks, before reviewer approval |
| One-time | $17,250 | Duplicate ($4,850) and unbilled revenue ($12,400) |
| Recurring per month | $2,200 | Contract creep ($1,000) and zombie license ($1,200) |
| Recurring, annualized | $26,400 | $2,200 x 12 |
| 12-month impact | $43,650 | One-time plus annualized recurring |
| Under review (excluded) | $450 | TXN-006 |

Say out loud that the annualized figure assumes volumes and prices stay the same, and that the data is synthetic.

### Synthetic stress test (100 records)

Generated by `scripts/make_synthetic.py` (seeded, reproducible). Files in `data/synthetic_100/`: `transactions.json`, `contracts.json`, and `answer_key.json` (never sent to the model). Mix: 32 true leaks ($201,055.86), 4 review items, 64 valid records, of which 28 are deliberate near-misses that must stay VALID. Five of the leaks are "hard" duplicates (vendor written with "Inc.", or amount off by $0.03).

Regenerate: `uv run python scripts/make_synthetic.py`

### Talking points
1. **TXN-005** shows precision: the same pattern as TXN-001 is cleared because the delivery notes differ and the PO allows partial deliveries.
2. **TXN-006** shows cold-start handling: no history, so the agent checks the signed contract and a reference cohort, flags the $450 for human review and does not block the customer.
3. Rules decide status, category and amount. Bedrock only writes the "why" and the action. If the model fails or returns invalid JSON, the deterministic text is used (`text source` in the dashboard, `reasoning_source` in the JSON).
4. A person approves before anything is acted on. Every decision, including overrides with a reason code, is kept.

---

## 4. Measured results (2026-12-15, `us-east-1`, synthetic data)

| Run | Result |
|-----|--------|
| 6 demo records, live | 6 of 6 `text source: bedrock`. Model latency 2.0 to 2.2 s per record. Whole run 2.6 s. Totals match the local run. |
| 100 records, live | 100 of 100 `bedrock`, 0 errors. 62 to 66 s inside the Lambda (8 parallel workers). Model latency median 1.9 s, p95 2.7 s, max 5.7 s. About 35,000 input and 13,000 output tokens. 104 MB memory used. |
| Accuracy vs answer key | 67/67 standard, 28/28 near-miss, 5/5 hard. 0 false positives. Flagged $201,055.86 equals the key. |
| Model does not change numbers | Live verdicts and amounts are identical to the deterministic engine. Every dollar figure in the model text traces to the record. The cold-start guardrail never triggered. |
| Dashboard in AWS Live mode, 100 records | About 84 s end to end, no errors. |

Caveats:
- The synthetic set and the rules were written together. A perfect score shows the rules handle the patterns that were planted, not that they will handle patterns in a real ledger.
- A few Bedrock calls took 18 to 24 s inside the Lambda even though the model reported 2 to 6 s. The likely cause is retry waits after throttling (adaptive retries are on). Not confirmed. It did not break the run.
- The first 100-record run, before the duplicate rule was made tolerant, found $177,171 and missed the five hard duplicates. The model text for those said "no duplicate". That is fixed (see `tests/test_duplicate_rule.py`).

---

## 5. Verify results

```bash
terraform -chdir=terraform output verify_commands   # list/read S3 reports, tail Lambda logs
```

Run the tests (no AWS needed):
```bash
uv run python -m pytest tests -q
```

---

## 6. Destroy

```bash
terraform -chdir=terraform destroy            # asks for confirmation
terraform -chdir=terraform destroy -auto-approve   # no prompt
```

Removes all 7 resources, including the bucket and every report in it. Stop the dashboard first if it is running (`pkill -f "server.port 8502"`), otherwise it keeps pointing at names that no longer exist.

Confirm nothing is left (replace the names with the ones from your last deploy, or use the prefix):
```bash
terraform -chdir=terraform state list                       # should print nothing
aws s3api list-buckets --query "Buckets[?starts_with(Name,'afld-demo')].Name" --output text
aws lambda list-functions --region us-east-1 --query "Functions[?starts_with(FunctionName,'afld-demo')].FunctionName" --output text
aws iam list-roles --query "Roles[?starts_with(RoleName,'afld-demo')].RoleName" --output text
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/afld-demo --region us-east-1 --query 'logGroups[].logGroupName' --output text
```
All four AWS commands should print nothing. After destroy the dashboard falls back to **Local mode**.

---

## Real data

- In AWS Live mode each record goes into the Bedrock prompt in your account, and the dashboard trace shows the full prompt on screen. Confirm that policy allows sending the data to Bedrock, and do not screen-share the trace with real customer names visible. Local mode sends nothing out.
- Keep real files out of git. `data/SF Service Agreement.csv` is git-ignored.
- The rules need invoice-level fields (vendor, amount, date, document id; for the other rules also unit rate and units, contract rates per PO, usage data). A contract list alone cannot drive them.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| Dashboard shows "Local mode" | No Terraform outputs or AWS credentials. Run `aws sts get-caller-identity`, then `terraform -chdir=terraform apply`, or set `AFLD_BUCKET` and `AFLD_FUNCTION`. After a destroy this is expected. |
| `Address already in use` on 8501 | Another Streamlit is running. Use `--server.port 8502` or stop the other one. |
| "Reviewer name is required." | Type your name under **Reviewer** in the left sidebar. |
| `text source: deterministic_fallback` | Bedrock call or JSON parse failed. Check model access in `us-east-1` and `aws logs tail /aws/lambda/<function> --since 10m` |
| `AccessDeniedException` from Bedrock | Enable the model in the Bedrock console for `us-east-1`, or pass another `bedrock_model_id` |
| `./run_demo.sh` says missing bucket or function | Run `terraform apply` first, or pass `--bucket` and `--function` |
| Lambda timeout | Raise `lambda_timeout_seconds` (default 300), or lower the load with the `BEDROCK_WORKERS` environment variable (default 8) |
| `Task timed out` on the dashboard after 330 s | The dashboard waits at most 330 s for the Lambda. A larger dataset needs both a longer Lambda timeout and a longer client timeout in `run_live()` |
| Reset button crashes in a headless test | Known artifact of Streamlit's test harness when a widget disappears. Not seen in the app. Check once by hand after a full recovery. |
