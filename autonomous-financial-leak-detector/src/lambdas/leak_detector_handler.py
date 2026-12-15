"""Financial Leak Detector Lambda.

Flow per transaction:
  1. Deterministic checks (contract / PO / duplicates / cold-start) decide status,
     category and recoverable amount. These are the source of truth.
  2. Amazon Bedrock writes the business-language reasoning and recommended action.
     If the call or the JSON parsing fails, the deterministic text is used.
"""

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import boto3
from botocore.config import Config

BUCKET = os.environ.get("AUDIT_REPORT_BUCKET", "")
MODEL_ID = os.environ.get("MODEL_ID", "")
REGION = os.environ.get("AWS_REGION_NAME", os.environ.get("AWS_REGION", "us-east-1"))
TRANSACTIONS_KEY = os.environ.get("TRANSACTIONS_KEY", "data/demo_transactions.json")
CONTRACTS_KEY = os.environ.get("CONTRACTS_KEY", "data/contracts_reference.json")
USE_BEDROCK = os.environ.get("USE_BEDROCK", "true").lower() == "true"
BEDROCK_WORKERS = max(1, int(os.environ.get("BEDROCK_WORKERS", "8")))

COLD_START_MAX_AGE_DAYS = 30
# Duplicate matching: amounts may differ by this much (rounding, tax); a contract can override it.
DUPLICATE_AMOUNT_TOLERANCE_USD = 0.05
_LEGAL_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
                   "plc", "gmbh", "sa", "lp", "llp"}
BLOCKING_WORDS = re.compile(r"\b(block|hold|withhold|retain|freeze|suspend|reject|deny)\b", re.I)

STATUSES = {"LEAK_DETECTED", "REVIEW_REQUIRED", "VALID"}
CATEGORIES = {
    "DUPLICATE_BILLING", "CONTRACT_CREEP", "UNBILLED_REVENUE",
    "ZOMBIE_SUBSCRIPTION", "COLD_START_DISCREPANCY", "NONE",
}

# Leaks whose recoverable amount repeats every billing cycle until corrected
RECURRING_CATEGORIES = {"CONTRACT_CREEP", "ZOMBIE_SUBSCRIPTION"}

_s3 = None
_bedrock = None
_client_lock = threading.Lock()


def _s3_client():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3", region_name=REGION)
    return _s3


def _bedrock_client():
    global _bedrock
    with _client_lock:
        if _bedrock is None:
            # Adaptive retries absorb throttling when records are explained in parallel.
            _bedrock = boto3.client(
                "bedrock-runtime", region_name=REGION,
                config=Config(retries={"max_attempts": 8, "mode": "adaptive"}, read_timeout=60),
            )
    return _bedrock


def _money(x):
    return f"${x:,.2f}"


def _verdict(status, category, amount, reasoning, action, evidence=None):
    return {
        "status": status,
        "leak_category": category,
        "recoverable_amount_usd": round(float(amount), 2),
        "reasoning": reasoning,
        "recommended_action": action,
        "evidence": evidence or {},
    }


# ---------------------------------------------------------------------------
# Deterministic checks
# ---------------------------------------------------------------------------
def check_cold_start(txn, contracts):
    contract = (contracts.get("contracts") or {}).get(txn.get("po_number") or "", {})
    cohort = (contracts.get("cohorts") or {}).get(txn.get("cohort") or "", {})
    signed = contract.get("signed_monthly_amount_usd")
    amount = txn["amount_usd"]
    fee_agreed = contract.get("implementation_fee_agreed", True)
    fee_lines = [li for li in txn.get("line_items", []) if "implement" in li["item"].lower()]
    fee = sum(li["amount_usd"] for li in fee_lines)

    if signed is not None and not fee_agreed and fee > 0:
        p95 = cohort.get("p95_first_invoice_usd")
        cohort_txt = (f" The reference cohort bills a P95 first invoice of {_money(p95)} "
                      f"and a typical implementation fee of {_money(cohort.get('typical_implementation_fee_usd', 0))}."
                      if p95 is not None else "")
        return _verdict(
            "REVIEW_REQUIRED", "COLD_START_DISCREPANCY", fee,
            f"New account ({txn['account_age_days']} days old, no history). The {_money(amount)} invoice "
            f"includes a {_money(fee)} implementation surcharge that is not in the signed contract "
            f"({_money(signed)} per month).{cohort_txt}",
            "Review the onboarding surcharge with Sales and Contracts without blocking the account; "
            "credit the surcharge if it is not supported by the signed agreement.",
            {"signed_amount": signed, "billed_amount": amount, "unagreed_fee": fee},
        )
    if signed is not None and amount > signed:
        diff = amount - signed
        return _verdict(
            "REVIEW_REQUIRED", "COLD_START_DISCREPANCY", diff,
            f"New account with no history. The {_money(amount)} invoice exceeds the signed contract "
            f"({_money(signed)}) by {_money(diff)}.",
            "Review the difference against the contract without blocking the account.",
            {"signed_amount": signed, "billed_amount": amount},
        )
    return None


def _norm_vendor(name):
    """Lowercase, drop punctuation and trailing legal suffixes: 'Atlas Staffing, Inc.' == 'atlas staffing'."""
    words = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).split()
    while words and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def check_duplicate(txn, contracts):
    contract = (contracts.get("contracts") or {}).get(txn.get("po_number") or "", {})
    window = contract.get("duplicate_window_days", 5)
    partial_ok = contract.get("partial_deliveries_allowed", False)
    tolerance = contract.get("duplicate_amount_tolerance_usd", DUPLICATE_AMOUNT_TOLERANCE_USD)
    my_date = date.fromisoformat(txn["date"])
    my_vendor = _norm_vendor(txn.get("vendor"))
    for other in txn.get("related_documents", []):
        if other.get("amount_usd") is None or not my_vendor or _norm_vendor(other.get("vendor")) != my_vendor:
            continue
        amount_diff = round(abs(other["amount_usd"] - txn["amount_usd"]), 2)
        if amount_diff > tolerance:
            continue
        vendor_match = "exact" if other.get("vendor") == txn.get("vendor") else "normalized"
        if other.get("document_id") == txn.get("document_id"):
            continue
        gap = abs((my_date - date.fromisoformat(other["date"])).days)
        if gap > window:
            continue
        mine, theirs = txn.get("delivery_ref"), other.get("delivery_ref")
        if partial_ok and mine and theirs and mine != theirs:
            return _verdict(
                "VALID", "NONE", 0,
                f"Two payments of {_money(txn['amount_usd'])} on the same day, but they match distinct partial "
                f"deliveries ({mine} and {theirs}) and the purchase order allows partial deliveries. "
                f"Their sum ({_money(txn['amount_usd'] * 2)}) equals the order total.",
                "Release both payments. No action required.",
                {"delivery_refs": [mine, theirs]},
            )
        diffs = []
        if amount_diff:
            diffs.append(f"the amounts differ by only {_money(amount_diff)}")
        if vendor_match == "normalized":
            diffs.append(f"the vendor name is written differently ('{other.get('vendor')}')")
        note = f" Although {' and '.join(diffs)}, it is the same charge." if diffs else ""
        return _verdict(
            "LEAK_DETECTED", "DUPLICATE_BILLING", txn["amount_usd"],
            f"Invoice {txn['document_id']} repeats the net amount of {_money(txn['amount_usd'])} from "
            f"{other['document_id']} for the same vendor, {gap} days apart, under a different invoice number.{note}",
            f"Block payment of {txn['document_id']} in the payment run and request a credit note from the vendor.",
            {"duplicate_of": other["document_id"], "days_apart": gap,
             "vendor_match": vendor_match, "amount_diff_usd": amount_diff},
        )
    return None


def check_contract_creep(txn, contracts):
    contract = (contracts.get("contracts") or {}).get(txn.get("po_number") or "", {})
    rate = contract.get("contracted_unit_rate_usd")
    billed = txn.get("billed_unit_rate_usd")
    if rate is None or billed is None or billed <= rate:
        return None
    units = txn.get("units", 1)
    over = round((billed - rate) * units, 2)
    months = txn.get("months_with_same_overbilling", 0)
    recurring = f" The same overbilling has repeated for {months} months." if months else ""
    return _verdict(
        "LEAK_DETECTED", "CONTRACT_CREEP", over,
        f"Billed {_money(billed)} per unit instead of the contracted {_money(rate)} "
        f"({contract.get('discount_pct', 0)}% agreed discount not applied) across {units} units: "
        f"overbilling of {_money(over)}.{recurring}",
        "Claim a credit note for the difference and correct the rate in the vendor master data.",
        {"billed_rate": billed, "contract_rate": rate, "units": units},
    )


def check_unbilled(txn, contracts):
    if txn.get("doc_type") != "service_order" or txn.get("operations_status") != "COMPLETED":
        return None
    if txn.get("invoice_issued"):
        return None
    contract = (contracts.get("contracts") or {}).get(txn.get("po_number") or "", {})
    value = contract.get("contracted_amount_usd", 0)
    ref = date.fromisoformat(contracts.get("reference_date", txn["date"]))
    days = (ref - date.fromisoformat(txn["completed_date"])).days
    return _verdict(
        "LEAK_DETECTED", "UNBILLED_REVENUE", value,
        f"Service order {txn['document_id']} was completed in operations {days} days ago and has no linked "
        f"invoice. Contracted revenue not collected: {_money(value)}.",
        f"Issue the pending invoice of {_money(value)} against {txn['po_number']}.",
        {"days_since_completion": days},
    )


def check_zombie(txn, contracts):
    if not txn.get("recurring") or txn.get("active_users", 1) != 0 or txn.get("cost_center"):
        return None
    return _verdict(
        "LEAK_DETECTED", "ZOMBIE_SUBSCRIPTION", txn["amount_usd"],
        f"Recurring charge of {_money(txn['amount_usd'])} with no active users (last login "
        f"{txn.get('last_login_days_ago', 'N/A')} days ago) and no cost center assigned.",
        "Cancel the license or reduce seats and stop the recurring charge. "
        f"Estimated annual savings: {_money(txn['amount_usd'] * 12)}.",
        {"active_users": 0, "cost_center": None},
    )


# (key, label, what it does, data sources it reads, function)
CHECKS = (
    ("cold_start", "Cold-start validation",
     "Compares the invoice with the signed contract and the reference cohort (new accounts only)",
     ["Invoice", "Signed contract", "Cohort benchmarks"], check_cold_start),
    ("duplicate", "Duplicate detection",
     "Same vendor and net amount inside the contract window; distinguishes partial deliveries",
     ["Invoice", "Related documents", "PO terms"], check_duplicate),
    ("contract_creep", "Contract rate check",
     "Billed unit rate versus contracted unit rate",
     ["Invoice", "PO contract rate"], check_contract_creep),
    ("unbilled", "Unbilled revenue check",
     "Service completed in operations with no linked invoice",
     ["Service order", "Operations status", "PO contract value"], check_unbilled),
    ("zombie", "Zombie subscription check",
     "Recurring charge with no active users and no cost center",
     ["Recurring charge", "Usage data", "Cost center"], check_zombie),
)


def evaluate_deterministic(txn, contracts):
    cold = (txn.get("prior_transaction_count", 1) == 0
            or txn.get("account_age_days", 9999) <= COLD_START_MAX_AGE_DAYS)
    verdict = None
    steps = []
    t_all = time.perf_counter()
    for key, label, what, sources, fn in CHECKS:
        step = {"check": key, "label": label, "what": what, "sources": sources}
        if key == "cold_start" and not cold:
            step.update(outcome="SKIPPED", note="Account has transaction history")
        elif verdict is not None:
            step.update(outcome="NOT_RUN", note="An earlier check already produced a verdict")
        else:
            t0 = time.perf_counter()
            found = fn(txn, contracts)
            step["ms"] = round((time.perf_counter() - t0) * 1000, 2)
            if found is None:
                step.update(outcome="NO_FINDING", evidence={})
            else:
                outcome = "CLEARED_AS_VALID" if found["status"] == "VALID" else "FINDING"
                step.update(outcome=outcome, evidence=found["evidence"])
                verdict = found
        steps.append(step)
    if verdict is None:
        verdict = _verdict("VALID", "NONE", 0,
                           "The transaction matches its contract and shows no duplicates.",
                           "No action required.")
    verdict["is_cold_start"] = bool(cold)
    verdict["trace_steps"] = steps
    verdict["rules_ms"] = round((time.perf_counter() - t_all) * 1000, 2)
    return verdict


# ---------------------------------------------------------------------------
# Bedrock: reasoning text only, never the verdict
# ---------------------------------------------------------------------------
def parse_llm_json(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model output")
    data = json.loads(text[start:end + 1])
    reasoning, action = data.get("reasoning"), data.get("recommended_action")
    if not (isinstance(reasoning, str) and reasoning.strip() and isinstance(action, str) and action.strip()):
        raise ValueError("missing or empty reasoning/recommended_action")
    return reasoning.strip(), action.strip()


def enrich_with_bedrock(txn, verdict):
    """Returns (reasoning, action, source, bedrock_trace)."""
    if not USE_BEDROCK or not MODEL_ID:
        return (verdict["reasoning"], verdict["recommended_action"], "deterministic",
                {"invoked": False, "note": "Bedrock disabled (local mode); deterministic text used"})
    cold_rule = (
        " This is a new account (cold start): the recommended action must send the item to human review and "
        "must NOT block, hold, withhold or suspend any payment, invoice or account."
        if verdict["is_cold_start"] else ""
    )
    prompt = (
        "You are a senior financial auditor writing alerts for a CFO. The verdict was already computed by "
        "deterministic rules and you must NOT change it. Write the why and the action in plain US business "
        "English: at most 2 sentences for 'reasoning' and 1 sentence for 'recommended_action'. Use only the "
        f"facts provided and do not invent figures.{cold_rule}\n\n"
        f"Transaction:\n{json.dumps(txn)}\n\n"
        f"Fixed verdict:\n{json.dumps({k: verdict[k] for k in ('status', 'leak_category', 'recoverable_amount_usd', 'is_cold_start', 'evidence')})}\n\n"
        f"Baseline explanation: {verdict['reasoning']}\n\n"
        'Reply ONLY with JSON: {"reasoning": "...", "recommended_action": "..."}'
    )
    info = {"invoked": True, "model_id": MODEL_ID, "prompt": prompt, "max_tokens": 400, "temperature": 0,
            "guardrail": {"applies": bool(verdict["is_cold_start"]), "triggered": False}}
    t0 = time.perf_counter()
    try:
        resp = _bedrock_client().converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 400, "temperature": 0},
        )
        info["wall_ms"] = int((time.perf_counter() - t0) * 1000)
        info["latency_ms"] = (resp.get("metrics") or {}).get("latencyMs")
        usage = resp.get("usage") or {}
        info["input_tokens"] = usage.get("inputTokens")
        info["output_tokens"] = usage.get("outputTokens")
        info["stop_reason"] = resp.get("stopReason")
        text = resp["output"]["message"]["content"][0]["text"]
        info["raw_response"] = text
        reasoning, action = parse_llm_json(text)
        info["json_valid"] = True
        if verdict["is_cold_start"] and BLOCKING_WORDS.search(action):
            print(f"[WARN] {txn['transaction_id']}: cold-start action suggests blocking; using deterministic action")
            info["guardrail"]["triggered"] = True
            return reasoning, verdict["recommended_action"], "bedrock+guard", info
        return reasoning, action, "bedrock", info
    except Exception as exc:  # noqa: BLE001 - any failure falls back to deterministic text
        info["wall_ms"] = int((time.perf_counter() - t0) * 1000)
        info["error"] = f"{type(exc).__name__}: {exc}"
        info.setdefault("json_valid", False)
        print(f"[WARN] {txn['transaction_id']}: Bedrock/parse failed ({type(exc).__name__}: {exc}); using fallback")
        return verdict["reasoning"], verdict["recommended_action"], "deterministic_fallback", info


def build_result(txn, verdict):
    reasoning, action, source, bedrock_info = enrich_with_bedrock(txn, verdict)
    result = {
        "transaction_id": txn["transaction_id"],
        "account_id": txn["account_id"],
        "is_cold_start": verdict["is_cold_start"],
        "status": verdict["status"],
        "leak_category": verdict["leak_category"],
        "recoverable_amount_usd": verdict["recoverable_amount_usd"],
        "reasoning": reasoning,
        "recommended_action": action,
    }
    validate_result(result)
    result["reasoning_source"] = source
    recurring = result["status"] == "LEAK_DETECTED" and result["leak_category"] in RECURRING_CATEGORIES
    result["recurrence"] = "monthly" if recurring else "one_time"
    result["annualized_usd"] = round(result["recoverable_amount_usd"] * 12, 2) if recurring else 0.0
    result["evidence"] = verdict["evidence"]
    result["trace"] = {
        "rules": {"steps": verdict["trace_steps"], "ms": verdict["rules_ms"]},
        "bedrock": bedrock_info,
    }
    return result


def validate_result(r):
    assert r["status"] in STATUSES, f"bad status {r['status']}"
    assert r["leak_category"] in CATEGORIES, f"bad category {r['leak_category']}"
    assert isinstance(r["is_cold_start"], bool)
    assert isinstance(r["recoverable_amount_usd"], (int, float)) and r["recoverable_amount_usd"] >= 0
    assert r["reasoning"] and r["recommended_action"]


def financial_impact(leaks):
    """Dollar view for the CFO. Only confirmed leaks count; items under review are excluded.

    one_time:   cash that can be claimed once (duplicate payment, unbilled revenue).
    recurring:  amount lost every month until the cause is fixed (rate not applied, unused license).
    The current month of a recurring leak is part of the 12-month run-rate, so it is not added twice.
    """
    one_time = [r for r in leaks if r["recurrence"] == "one_time"]
    monthly = [r for r in leaks if r["recurrence"] == "monthly"]
    by_cat = {}
    for r in leaks:
        c = by_cat.setdefault(r["leak_category"], {"count": 0, "recoverable_now_usd": 0.0, "annualized_usd": 0.0})
        c["count"] += 1
        c["recoverable_now_usd"] = round(c["recoverable_now_usd"] + r["recoverable_amount_usd"], 2)
        c["annualized_usd"] = round(c["annualized_usd"] + r["annualized_usd"], 2)
    one_time_usd = round(sum(r["recoverable_amount_usd"] for r in one_time), 2)
    monthly_usd = round(sum(r["recoverable_amount_usd"] for r in monthly), 2)
    annual_usd = round(sum(r["annualized_usd"] for r in monthly), 2)
    return {
        "recoverable_now_usd": round(one_time_usd + monthly_usd, 2),
        "one_time_usd": one_time_usd,
        "recurring_monthly_usd": monthly_usd,
        "recurring_annualized_usd": annual_usd,
        "twelve_month_impact_usd": round(one_time_usd + annual_usd, 2),
        "by_category": by_cat,
        "assumption": "Recurring leaks are projected at 12 times the current monthly amount and assume no change "
                      "in volume or price. Items under review are excluded.",
    }


def summarize(results):
    leaks = [r for r in results if r["status"] == "LEAK_DETECTED"]
    reviews = [r for r in results if r["status"] == "REVIEW_REQUIRED"]
    valid = [r for r in results if r["status"] == "VALID"]
    return {
        "total_transactions": len(results),
        "alerts": len(leaks) + len(reviews),
        "leaks_detected": len(leaks),
        "review_required": len(reviews),
        "valid": len(valid),
        "total_recoverable_cash_usd": round(sum(r["recoverable_amount_usd"] for r in leaks), 2),
        "under_review_usd": round(sum(r["recoverable_amount_usd"] for r in reviews), 2),
        "financial_impact": financial_impact(leaks),
    }


def run(transactions, contracts, workers=None):
    """Rules run per record; the Bedrock explanations run in parallel. Result order matches the input."""
    workers = workers or BEDROCK_WORKERS

    def one(t):
        t0 = time.perf_counter()
        r = build_result(t, evaluate_deterministic(t, contracts))
        r["trace"]["total_ms"] = int((time.perf_counter() - t0) * 1000)
        return r

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, transactions))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_id": MODEL_ID if USE_BEDROCK else None,
        "workers": workers,
        "wall_ms": int((time.perf_counter() - started) * 1000),
        "results": results,
        "summary": summarize(results),
    }


def _read(key):
    return json.loads(_s3_client().get_object(Bucket=BUCKET, Key=key)["Body"].read())


def _key(event, name, default):
    """Optional per-invoke dataset keys, limited to data/ in the bucket."""
    key = (event or {}).get(name) or default
    if not (key.startswith("data/") and ".." not in key):
        raise ValueError(f"{name} must be under data/: {key!r}")
    return key


def handler(event, context):
    report = run(_read(_key(event, "transactions_key", TRANSACTIONS_KEY)),
                 _read(_key(event, "contracts_key", CONTRACTS_KEY)))
    key = f"reports/leak_report_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    _s3_client().put_object(Bucket=BUCKET, Key=key, Body=json.dumps(report, indent=2, ensure_ascii=False).encode(),
                            ContentType="application/json")
    print(f"[INFO] report written to s3://{BUCKET}/{key}")
    report["report_s3_key"] = key
    return report
