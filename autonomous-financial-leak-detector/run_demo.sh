#!/usr/bin/env bash
# Uploads the data, runs the Lambda and prints the executive summary.
# Usage: ./run_demo.sh [--bucket B --function F --region R]
# With no arguments it reads the values from `terraform output`.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
BUCKET=""; FUNCTION=""; REGION=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bucket)   BUCKET="$2";   shift 2 ;;
    --function) FUNCTION="$2"; shift 2 ;;
    --region)   REGION="$2";   shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

tf_out() { terraform -chdir="$ROOT/terraform" output -raw "$1" 2>/dev/null || true; }
BUCKET="${BUCKET:-$(tf_out s3_bucket_name)}"
FUNCTION="${FUNCTION:-$(tf_out lambda_function_name)}"
REGION="${REGION:-$(terraform -chdir="$ROOT/terraform" console <<<'var.aws_region' 2>/dev/null | tr -d '"' || true)}"
REGION="${REGION:-us-east-1}"

if [[ -z "$BUCKET" || -z "$FUNCTION" ]]; then
  echo "Missing bucket or function. Run 'terraform apply' or pass --bucket/--function." >&2
  exit 1
fi

OUT="$(mktemp /tmp/afld_report.XXXXXX.json)"
RESP="$(mktemp /tmp/afld_resp.XXXXXX.json)"
trap 'rm -f "$RESP"' EXIT

echo "[1/3] Uploading data to s3://$BUCKET/data/"
aws s3 cp "$ROOT/data/demo_transactions.json"  "s3://$BUCKET/data/demo_transactions.json"  --region "$REGION" --only-show-errors
aws s3 cp "$ROOT/data/contracts_reference.json" "s3://$BUCKET/data/contracts_reference.json" --region "$REGION" --only-show-errors

echo "[2/3] Running Lambda $FUNCTION"
META="$(aws lambda invoke --cli-read-timeout 0 --function-name "$FUNCTION" --region "$REGION" \
  --cli-binary-format raw-in-base64-out --payload '{}' "$RESP" --output json)"
if echo "$META" | grep -q FunctionError; then
  echo "The Lambda failed:" >&2; cat "$RESP" >&2; exit 1
fi
cp "$RESP" "$OUT"

echo "[3/3] Results"
python3 - "$OUT" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
ICON = {"LEAK_DETECTED": "[LEAK]    ", "REVIEW_REQUIRED": "[REVIEW]  ", "VALID": "[VALID]   "}
print()
for r in d["results"]:
    cs = " (cold-start)" if r["is_cold_start"] else ""
    print(f'{ICON[r["status"]]} {r["transaction_id"]} | {r["account_id"]}{cs} | {r["leak_category"]} | ${r["recoverable_amount_usd"]:,.2f}')
    print(f'    Why:    {r["reasoning"]}')
    print(f'    Action: {r["recommended_action"]}')
    print(f'    (text source: {r["reasoning_source"]})')
    print()
s = d["summary"]
print("=" * 60)
print(" EXECUTIVE SUMMARY")
print("=" * 60)
print(f' Total recoverable cash   : ${s["total_recoverable_cash_usd"]:,.2f} USD')
print(f' Under review (excluded) : ${s["under_review_usd"]:,.2f} USD')
print(f' Alerts                  : {s["alerts"]} ({s["leaks_detected"]} leaks, {s["review_required"]} for review)')
print(f' Valid cases             : {s["valid"]} of {s["total_transactions"]}')
print("=" * 60)
print(f' Report in S3: {d.get("report_s3_key")}')
PY
echo "Full JSON: $OUT"
