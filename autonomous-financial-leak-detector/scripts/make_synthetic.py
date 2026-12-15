"""Generate the 100-record SYNTHETIC stress-test set.

Writes to data/synthetic_100/:
  transactions.json   input for the engine (no hints about the right answer)
  contracts.json      contract / PO reference
  answer_key.json     expected verdict per record, kept apart so it never reaches the model prompt

Deterministic (seeded). Not real data.
    uv run python scripts/make_synthetic.py
"""

import json
import random
from datetime import date, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "synthetic_100"
REF = date(2026, 12, 8)
VENDORS = ["Northwind Cloud", "BlueRidge Logistics", "Helix Analytics", "Cobalt Security", "Summit Facilities",
           "Pioneer Telecom", "Lumen Print", "Atlas Staffing", "Verdant Energy", "Keystone Legal",
           "Orbit Software", "Redwood Catering", "Tidewater Freight", "Granite Office Supply",
           "Meridian Insurance", "Zenith Devices", "Harbor Payroll", "Falcon Courier", "Juniper Labs", "Quarry Hosting"]
CUSTOMERS = ["Orion Retail", "Delta Grocers", "Maple Clinics", "Vector Autos", "Sunrise Hotels",
             "Cedar Schools", "Polar Foods", "Ridge Builders", "Echo Media", "Nova Pharma"]

rng = random.Random(42)
txns, key = [], {}
contracts = {}
n_po = 0


def po():
    global n_po
    n_po += 1
    return f"PO-S-{n_po:03d}"


def d(offset_days):
    return (REF - timedelta(days=offset_days)).isoformat()


def money(lo, hi):
    return round(rng.uniform(lo, hi), 2)


def add(txn, status, category, amount, difficulty, note):
    txns.append(txn)
    key[id(txn)] = {"expected_status": status, "expected_category": category,
                    "expected_amount_usd": round(amount, 2), "difficulty": difficulty, "note": note}


def base(vendor, amount, doc_type="invoice", **kw):
    p = po()
    t = {"account_id": f"ACC-{rng.randint(1000, 9999)}", "vendor": vendor, "doc_type": doc_type,
         "document_id": f"INV-S{rng.randint(100000, 999999)}", "po_number": p, "amount_usd": amount,
         "date": d(rng.randint(2, 12)), "description": f"{vendor} services",
         "account_age_days": rng.randint(200, 1800), "prior_transaction_count": rng.randint(8, 70)}
    t.update(kw)
    return t, p


def rel(t, **kw):
    r = {"doc_type": "invoice", "document_id": f"INV-S{rng.randint(100000, 999999)}", "vendor": t["vendor"],
         "amount_usd": t["amount_usd"], "date": t["date"], "status": "approved_for_payment"}
    r.update(kw)
    return r


# A. clean valid invoices (36)
for _ in range(36):
    v = rng.choice(VENDORS); amt = money(300, 9000)
    t, p = base(v, amt, description=f"{v} monthly service")
    contracts[p] = {"vendor": v, "monthly_amount_usd": amt, "duplicate_window_days": 5}
    add(t, "VALID", "NONE", 0, "standard", "clean invoice")

# B. near-miss duplicates that must stay VALID (12)
for _ in range(4):  # same vendor and amount, but the previous month's recurring invoice
    v = rng.choice(VENDORS); amt = money(500, 6000)
    t, p = base(v, amt, description=f"{v} monthly service")
    t["related_documents"] = [rel(t, date=(date.fromisoformat(t["date"]) - timedelta(days=rng.randint(28, 31))).isoformat())]
    contracts[p] = {"vendor": v, "monthly_amount_usd": amt, "duplicate_window_days": 5}
    add(t, "VALID", "NONE", 0, "near_miss", "same amount, previous billing cycle")
for _ in range(4):  # same amount, different vendor
    v = rng.choice(VENDORS); other = rng.choice([x for x in VENDORS if x != v]); amt = money(500, 6000)
    t, p = base(v, amt)
    t["related_documents"] = [rel(t, vendor=other, date=(date.fromisoformat(t["date"]) - timedelta(days=1)).isoformat())]
    contracts[p] = {"vendor": v, "monthly_amount_usd": amt, "duplicate_window_days": 5}
    add(t, "VALID", "NONE", 0, "near_miss", "same amount, different vendor")
for _ in range(4):  # two partial deliveries, PO allows it
    v = rng.choice(VENDORS); amt = money(800, 4000); n = rng.randint(100, 999)
    t, p = base(v, amt, doc_type="payment", delivery_ref=f"REM-{n}-1", description="Partial delivery 1 of 2")
    t["related_documents"] = [rel(t, doc_type="payment", delivery_ref=f"REM-{n}-2")]
    contracts[p] = {"vendor": v, "total_amount_usd": amt * 2, "partial_deliveries_allowed": True}
    add(t, "VALID", "NONE", 0, "near_miss", "partial deliveries, allowed by PO")

# C. true duplicates (8)
for _ in range(8):
    v = rng.choice(VENDORS); amt = money(700, 9000)
    t, p = base(v, amt)
    t["related_documents"] = [rel(t, date=(date.fromisoformat(t["date"]) - timedelta(days=rng.randint(1, 4))).isoformat())]
    contracts[p] = {"vendor": v, "monthly_amount_usd": amt, "duplicate_window_days": 5}
    add(t, "LEAK_DETECTED", "DUPLICATE_BILLING", amt, "standard", "exact duplicate under a new invoice number")

# D. hard duplicates the exact-match rule is expected to MISS (5)
for i in range(5):
    v = rng.choice(VENDORS); amt = money(700, 9000)
    t, p = base(v, amt)
    if i < 3:   # vendor name written differently
        t["related_documents"] = [rel(t, vendor=v + " Inc.", date=(date.fromisoformat(t["date"]) - timedelta(days=2)).isoformat())]
        note = "same invoice, vendor name differs ('Inc.')"
    else:       # amount differs by a few cents (tax rounding)
        t["related_documents"] = [rel(t, amount_usd=round(amt + 0.03, 2), date=(date.fromisoformat(t["date"]) - timedelta(days=2)).isoformat())]
        note = "same invoice, amount differs by $0.03"
    contracts[p] = {"vendor": v, "monthly_amount_usd": amt, "duplicate_window_days": 5}
    add(t, "LEAK_DETECTED", "DUPLICATE_BILLING", amt, "hard", note)

# E. contract creep: 7 true, 4 billed at the contracted rate (11)
for i in range(11):
    v = rng.choice(VENDORS); units = rng.choice([120, 250, 400, 500, 800]); rate = rng.choice([12.0, 15.0, 18.0, 22.0])
    over = i < 7
    billed = round(rate * rng.choice([1.08, 1.10, 1.15]), 2) if over else rate
    t, p = base(v, round(units * billed, 2), units=units, billed_unit_rate_usd=billed,
                description=f"{v} usage, {units} units")
    if over:
        t["months_with_same_overbilling"] = rng.randint(1, 5)
    contracts[p] = {"vendor": v, "list_unit_rate_usd": round(rate * 1.1, 2), "contracted_unit_rate_usd": rate}
    if over:
        add(t, "LEAK_DETECTED", "CONTRACT_CREEP", (billed - rate) * units, "standard", "billed above contracted unit rate")
    else:
        add(t, "VALID", "NONE", 0, "near_miss", "billed at the contracted rate")

# F. unbilled revenue: 6 true, 3 already invoiced, 2 still in progress (11)
for i in range(11):
    c = rng.choice(CUSTOMERS); value = money(2000, 30000)
    t, p = base(f"Customer: {c} (own service)", 0.0, doc_type="service_order",
                description="Implementation order", operations_status="COMPLETED",
                completed_date=d(rng.randint(10, 40)), invoice_issued=False)
    t["document_id"] = f"SO-S{rng.randint(10000, 99999)}"
    contracts[p] = {"customer": c, "contracted_amount_usd": value, "billing_trigger": "service_order_completed"}
    if i < 6:
        add(t, "LEAK_DETECTED", "UNBILLED_REVENUE", value, "standard", "completed, never invoiced")
    elif i < 9:
        t["invoice_issued"] = True
        add(t, "VALID", "NONE", 0, "near_miss", "completed and already invoiced")
    else:
        t["operations_status"] = "IN_PROGRESS"; t.pop("completed_date")
        add(t, "VALID", "NONE", 0, "near_miss", "not completed yet")

# G. zombie subscriptions: 6 true, 3 with a cost center, 3 with active users (12)
for i in range(12):
    v = rng.choice(VENDORS); amt = money(150, 3000)
    t, p = base(v, amt, doc_type="recurring_charge", recurring=True, description=f"{v} licenses, recurring monthly",
                active_users=0, last_login_days_ago=rng.randint(60, 400), cost_center=None, po_number=None)
    contracts_key = None
    if i < 6:
        add(t, "LEAK_DETECTED", "ZOMBIE_SUBSCRIPTION", amt, "standard", "0 users, no cost center")
    elif i < 9:
        t["cost_center"] = f"CC-{rng.randint(100, 999)}"
        add(t, "VALID", "NONE", 0, "near_miss", "0 users but an owner (cost center) exists")
    else:
        t["active_users"] = rng.randint(2, 40); t["last_login_days_ago"] = rng.randint(0, 5)
        add(t, "VALID", "NONE", 0, "near_miss", "license in use")

# H. new accounts: 4 with an unagreed surcharge, 1 clean (5)
for i in range(5):
    c = rng.choice(CUSTOMERS); signed = money(900, 2500); fee = rng.choice([250.0, 450.0, 600.0, 900.0])
    t, p = base(f"Customer: {c} (new account)", signed + (fee if i < 4 else 0), cohort="mid_market_onboarding",
                description="First invoice", account_age_days=rng.randint(1, 20), prior_transaction_count=0)
    t["line_items"] = [{"item": "Monthly platform subscription", "amount_usd": signed}]
    if i < 4:
        t["line_items"].append({"item": "Implementation surcharge", "amount_usd": fee})
    contracts[p] = {"customer": c, "signed_monthly_amount_usd": signed, "implementation_fee_agreed": False}
    if i < 4:
        add(t, "REVIEW_REQUIRED", "COLD_START_DISCREPANCY", fee, "standard", "unagreed surcharge on first invoice")
    else:
        add(t, "VALID", "NONE", 0, "near_miss", "new account, invoice matches the signed contract")

# shuffle, then assign sequential ids
order = list(range(len(txns)))
rng.shuffle(order)
answer = {}
final = []
for n, idx in enumerate(order, start=101):
    t = txns[idx]
    t = {"transaction_id": f"TXN-{n}", **t}
    final.append(t)
    answer[t["transaction_id"]] = key[id(txns[idx])]
assert len(final) == 100, len(final)
assert len({t["document_id"] for t in final}) == 100, "document ids must be unique"

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "transactions.json").write_text(json.dumps(final, indent=2))
(OUT / "contracts.json").write_text(json.dumps({
    "contracts": contracts,
    "cohorts": {"mid_market_onboarding": {"avg_first_invoice_usd": 1500.0, "p95_first_invoice_usd": 2600.0,
                                          "typical_implementation_fee_usd": 0.0}},
    "reference_date": REF.isoformat(),
    "_note": "SYNTHETIC stress-test data. Not real."}, indent=2))
(OUT / "answer_key.json").write_text(json.dumps(answer, indent=2))
leaks = [a for a in answer.values() if a["expected_status"] == "LEAK_DETECTED"]
print(f"wrote {len(final)} records to {OUT}")
print(f"expected: {len(leaks)} leaks (${sum(a['expected_amount_usd'] for a in leaks):,.2f}), "
      f"{sum(a['expected_status'] == 'REVIEW_REQUIRED' for a in answer.values())} review, "
      f"{sum(a['expected_status'] == 'VALID' for a in answer.values())} valid")
