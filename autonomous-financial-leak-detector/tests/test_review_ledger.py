import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src" / "lambdas"))

import json  # noqa: E402

from review_ledger import Ledger, build_receipt, flaggable  # noqa: E402


@pytest.fixture(scope="module")
def report(monkeypatch_module=None):
    import os
    os.environ["USE_BEDROCK"] = "false"
    import leak_detector_handler as h
    txns = json.loads((ROOT / "data" / "demo_transactions.json").read_text())
    contracts = json.loads((ROOT / "data" / "contracts_reference.json").read_text())
    return txns, h.run(txns, contracts)


@pytest.fixture
def receipts(report):
    txns, rep = report
    by_id = {t["transaction_id"]: t for t in txns}
    return {r["transaction_id"]: build_receipt(r, by_id[r["transaction_id"]], rep)
            for r in flaggable(rep["results"])}


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "log.jsonl")


def test_valid_records_are_not_queued(report):
    _, rep = report
    assert {r["transaction_id"] for r in flaggable(rep["results"])} == {
        "TXN-001", "TXN-002", "TXN-003", "TXN-004", "TXN-006"}


def test_receipt_names_rule_and_records(receipts):
    rc = receipts["TXN-001"]
    assert rc["rule"]["check"] == "duplicate"
    assert rc["records_compared"]["related_documents"] == ["INV-88421-A"]
    assert rc["flagged_usd"] == 4850.0


def test_three_numbers_stay_separate(ledger, receipts):
    ledger.decide(receipts["TXN-001"], "APPROVED", "ana")
    ledger.record_recovery("TXN-001:INV-88421-B", 1000, "ana")
    f = ledger.funnel(list(receipts.values()))
    assert f["flagged_usd"] == 19900.0
    assert f["confirmed_usd"] == 4850.0
    assert f["recovered_usd"] == 1000.0


def test_reject_needs_reason_and_is_stored_as_override(ledger, receipts):
    with pytest.raises(ValueError):
        ledger.decide(receipts["TXN-002"], "REJECTED", "ana")
    ledger.decide(receipts["TXN-002"], "REJECTED", "ana", reason_code="CONTRACT_AMENDED")
    assert ledger.funnel(list(receipts.values()))["overridden"] == 1
    assert ledger.overrides_by_rule()["contract_creep"]["reasons"] == {"CONTRACT_AMENDED": 1}


def test_adjust_bounds(ledger, receipts):
    rc = receipts["TXN-003"]
    for bad in (0, 12400, 20000, None):
        with pytest.raises(ValueError):
            ledger.decide(rc, "ADJUSTED", "ana", confirmed_usd=bad, reason_code="AMOUNT_INCORRECT")
    ledger.decide(rc, "ADJUSTED", "ana", confirmed_usd=10000, reason_code="AMOUNT_INCORRECT")
    assert ledger.state()["TXN-003:SO-20917"]["confirmed_usd"] == 10000


def test_cannot_recover_more_than_confirmed(ledger, receipts):
    ledger.decide(receipts["TXN-004"], "APPROVED", "ana")
    ledger.record_recovery("TXN-004:SUB-ST-7712-DEC", 1000, "ana")
    with pytest.raises(ValueError):
        ledger.record_recovery("TXN-004:SUB-ST-7712-DEC", 201, "ana")


def test_cannot_recover_unconfirmed_or_rejected(ledger, receipts):
    with pytest.raises(ValueError):
        ledger.record_recovery("TXN-001:INV-88421-B", 10, "ana")
    ledger.decide(receipts["TXN-001"], "REJECTED", "ana", reason_code="ALREADY_CREDITED")
    with pytest.raises(ValueError):
        ledger.record_recovery("TXN-001:INV-88421-B", 10, "ana")


def test_redecision_keeps_history_and_respects_recovered(ledger, receipts):
    rc = receipts["TXN-001"]
    ledger.decide(rc, "APPROVED", "ana")
    ledger.record_recovery(rc["flag_key"], 3000, "ana")
    with pytest.raises(ValueError):
        ledger.decide(rc, "REJECTED", "bo", reason_code="OTHER", note="changed my mind")
    ledger.decide(rc, "ADJUSTED", "bo", confirmed_usd=3500, reason_code="AMOUNT_INCORRECT")
    s = ledger.state()[rc["flag_key"]]
    assert s["confirmed_usd"] == 3500 and s["recovered_usd"] == 3000
    assert len(s["history"]) == 3


def test_reviewer_required(ledger, receipts):
    with pytest.raises(ValueError):
        ledger.decide(receipts["TXN-001"], "APPROVED", "  ")
