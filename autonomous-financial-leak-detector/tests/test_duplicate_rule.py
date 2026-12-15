import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src" / "lambdas"))
os.environ["USE_BEDROCK"] = "false"

import leak_detector_handler as h  # noqa: E402

CONTRACTS = {"contracts": {"PO-1": {"duplicate_window_days": 5}}}


def txn(vendor="Atlas Staffing", amount=1000.0, date="2026-12-06", related=None):
    return {"transaction_id": "T", "account_id": "A", "vendor": vendor, "doc_type": "invoice",
            "document_id": "INV-B", "po_number": "PO-1", "amount_usd": amount, "date": date,
            "account_age_days": 500, "prior_transaction_count": 20,
            "related_documents": related or []}


def other(vendor="Atlas Staffing", amount=1000.0, date="2026-12-04", doc="INV-A", **kw):
    return {"doc_type": "invoice", "document_id": doc, "vendor": vendor, "amount_usd": amount, "date": date, **kw}


def verdict(t):
    return h.check_duplicate(t, CONTRACTS)


def test_exact_duplicate():
    v = verdict(txn(related=[other()]))
    assert v["leak_category"] == "DUPLICATE_BILLING" and v["recoverable_amount_usd"] == 1000.0
    assert v["evidence"]["vendor_match"] == "exact" and v["evidence"]["amount_diff_usd"] == 0


def test_vendor_suffix_is_ignored():
    for name in ("Atlas Staffing Inc.", "ATLAS STAFFING, LLC", "atlas staffing Ltd"):
        v = verdict(txn(related=[other(vendor=name)]))
        assert v and v["evidence"]["vendor_match"] == "normalized", name


def test_amount_within_tolerance_matches_and_reports_the_diff():
    v = verdict(txn(related=[other(amount=1000.03)]))
    assert v["evidence"]["amount_diff_usd"] == 0.03
    assert v["recoverable_amount_usd"] == 1000.0  # the amount on THIS invoice


def test_amount_outside_tolerance_does_not_match():
    assert verdict(txn(related=[other(amount=1000.10)])) is None
    assert verdict(txn(related=[other(amount=1100.0)])) is None


def test_different_vendor_does_not_match():
    assert verdict(txn(related=[other(vendor="Atlas Logistics")])) is None
    assert verdict(txn(related=[other(vendor="Atlas")])) is None  # a prefix is not the same vendor


def test_outside_window_and_same_document_do_not_match():
    assert verdict(txn(related=[other(date="2026-11-06")])) is None
    assert verdict(txn(related=[other(doc="INV-B")])) is None


def test_missing_amount_or_vendor_is_safe():
    assert verdict(txn(related=[{"document_id": "X", "vendor": "Atlas Staffing", "date": "2026-12-04"}])) is None
    assert verdict(txn(vendor="Inc.", related=[other(vendor="LLC")])) is None  # nothing left after stripping


def test_partial_deliveries_still_valid():
    t = txn(related=[other(delivery_ref="R-2")])
    t["delivery_ref"] = "R-1"
    c = {"contracts": {"PO-1": {"duplicate_window_days": 5, "partial_deliveries_allowed": True}}}
    v = h.check_duplicate(t, c)
    assert v["status"] == "VALID"
