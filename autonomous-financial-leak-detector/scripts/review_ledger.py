"""Review ledger for AFLD flags.

Rules flag, a person decides, and every decision is kept. The ledger is an
append-only JSON Lines file. Current state is derived by replaying the events,
so an override is never lost when a later decision replaces it.

Three amounts are tracked separately for each flag:
  flagged_usd    what the rules found
  confirmed_usd  what a reviewer approved
  recovered_usd  cash actually received

Demo scope: a local file with a free-text reviewer name. In production this
would be a database table and the reviewer would come from the identity provider.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "review_log.jsonl"

REASON_CODES = {
    "LEGITIMATE_CHARGE": "Legitimate charge (agreed or expected)",
    "ALREADY_CREDITED": "Credit already issued",
    "CONTRACT_AMENDED": "Contract amended or exception approved",
    "AMOUNT_INCORRECT": "Flag is right, amount is wrong",
    "INSUFFICIENT_EVIDENCE": "Evidence is not sufficient",
    "OTHER": "Other (explain in the note)",
}

APPROVED, ADJUSTED, REJECTED, PENDING = "APPROVED", "ADJUSTED", "REJECTED", "PENDING"
DECISIONS = (APPROVED, ADJUSTED, REJECTED)
# A reviewer who adjusts or rejects is disagreeing with the rule.
OVERRIDES = (ADJUSTED, REJECTED)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _cents(x) -> int:
    return int(round(float(x) * 100))


def flag_key(result: dict, txn: dict) -> str:
    return f"{result['transaction_id']}:{txn['document_id']}"


def flaggable(results: list[dict]) -> list[dict]:
    """Everything the rules did not clear as VALID goes to a reviewer."""
    return [r for r in results if r["status"] != "VALID"]


def build_receipt(result: dict, txn: dict, report: dict) -> dict:
    """What was compared, which rule fired, and which model wrote the text."""
    steps = (result.get("trace") or {}).get("rules", {}).get("steps", [])
    fired = next((s for s in steps if s["outcome"] == "FINDING"), None)
    related = [d["document_id"] for d in txn.get("related_documents", [])]
    return {
        "flag_key": flag_key(result, txn),
        "transaction_id": result["transaction_id"],
        "document_id": txn["document_id"],
        "vendor": txn.get("vendor"),
        "status": result["status"],
        "leak_category": result["leak_category"],
        "flagged_usd": result["recoverable_amount_usd"],
        "rule": {
            "check": fired["check"] if fired else None,
            "label": fired["label"] if fired else None,
            "evidence": result.get("evidence", {}),
        },
        "records_compared": {
            "document": txn["document_id"],
            "related_documents": related,
            "purchase_order": txn.get("po_number"),
            "data_sources": fired["sources"] if fired else [],
        },
        "text_source": result.get("reasoning_source"),
        "model_id": report.get("model_id"),
        "report_generated_at": report.get("generated_at"),
    }


class Ledger:
    def __init__(self, path: Path | str = DEFAULT_PATH):
        self.path = Path(path)

    # -- storage ------------------------------------------------------------
    def events(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open() as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _append(self, event: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    def reset(self) -> None:
        if self.path.exists():
            self.path.unlink()

    # -- writes -------------------------------------------------------------
    def decide(self, receipt: dict, decision: str, reviewer: str,
               confirmed_usd: float | None = None, reason_code: str | None = None,
               note: str = "") -> dict:
        """Record a reviewer decision. Raises ValueError if it is not valid."""
        reviewer = (reviewer or "").strip()
        note = (note or "").strip()
        flagged = receipt["flagged_usd"]
        if not reviewer:
            raise ValueError("Reviewer name is required.")
        if decision not in DECISIONS:
            raise ValueError(f"Unknown decision {decision!r}.")

        if decision == APPROVED:
            confirmed = flagged
        elif decision == REJECTED:
            confirmed = 0.0
        else:
            if confirmed_usd is None:
                raise ValueError("Enter the confirmed amount.")
            confirmed = round(float(confirmed_usd), 2)
            if not 0 < _cents(confirmed) < _cents(flagged):
                raise ValueError(f"Adjusted amount must be above $0 and below the flagged ${flagged:,.2f}.")

        if decision in OVERRIDES:
            if reason_code not in REASON_CODES:
                raise ValueError("Choose a reason code for an adjustment or rejection.")
            if reason_code == "OTHER" and not note:
                raise ValueError("Explain the reason in the note.")
        else:
            reason_code = None

        current = self.state().get(receipt["flag_key"])
        if current and _cents(confirmed) < _cents(current["recovered_usd"]):
            raise ValueError(
                f"${current['recovered_usd']:,.2f} is already recorded as recovered, "
                f"so the confirmed amount cannot drop below it.")

        event = {
            "ts": _now(), "type": "decision", "flag_key": receipt["flag_key"],
            "decision": decision, "reviewer": reviewer, "confirmed_usd": confirmed,
            "flagged_usd": flagged, "reason_code": reason_code, "note": note,
            "receipt": receipt,
        }
        self._append(event)
        return event

    def record_recovery(self, flag_key_: str, amount_usd: float, reviewer: str, note: str = "") -> dict:
        """Record cash received against a confirmed flag."""
        reviewer = (reviewer or "").strip()
        if not reviewer:
            raise ValueError("Reviewer name is required.")
        state = self.state().get(flag_key_)
        if not state or state["confirmed_usd"] <= 0:
            raise ValueError("Only a confirmed flag can have recovered cash.")
        amount = round(float(amount_usd), 2)
        if amount <= 0:
            raise ValueError("Recovered amount must be above $0.")
        if _cents(state["recovered_usd"]) + _cents(amount) > _cents(state["confirmed_usd"]):
            left = state["confirmed_usd"] - state["recovered_usd"]
            raise ValueError(f"Only ${left:,.2f} of the confirmed amount is still outstanding.")
        event = {"ts": _now(), "type": "recovery", "flag_key": flag_key_,
                 "amount_usd": amount, "reviewer": reviewer, "note": (note or "").strip()}
        self._append(event)
        return event

    # -- reads --------------------------------------------------------------
    def state(self) -> dict[str, dict]:
        """Current state per flag, replayed from the events."""
        out: dict[str, dict] = {}
        for ev in self.events():
            key = ev["flag_key"]
            s = out.setdefault(key, {
                "flag_key": key, "decision": PENDING, "flagged_usd": 0.0, "confirmed_usd": 0.0,
                "recovered_usd": 0.0, "reviewer": None, "reason_code": None, "note": "",
                "decided_at": None, "receipt": None, "history": [],
            })
            s["history"].append(ev)
            if ev["type"] == "decision":
                s.update(decision=ev["decision"], flagged_usd=ev["flagged_usd"],
                         confirmed_usd=ev["confirmed_usd"], reviewer=ev["reviewer"],
                         reason_code=ev["reason_code"], note=ev["note"],
                         decided_at=ev["ts"], receipt=ev["receipt"])
            elif ev["type"] == "recovery":
                s["recovered_usd"] = round(s["recovered_usd"] + ev["amount_usd"], 2)
        return out

    def funnel(self, receipts: list[dict]) -> dict:
        """The three numbers, for the flags in the current report."""
        state = self.state()
        flagged = confirmed = recovered = 0.0
        counts = {PENDING: 0, APPROVED: 0, ADJUSTED: 0, REJECTED: 0}
        for rc in receipts:
            s = state.get(rc["flag_key"])
            flagged += rc["flagged_usd"]
            if s:
                confirmed += s["confirmed_usd"]
                recovered += s["recovered_usd"]
                counts[s["decision"]] += 1
            else:
                counts[PENDING] += 1
        decided = len(receipts) - counts[PENDING]
        overridden = counts[ADJUSTED] + counts[REJECTED]
        return {
            "flagged_usd": round(flagged, 2), "confirmed_usd": round(confirmed, 2),
            "recovered_usd": round(recovered, 2), "counts": counts,
            "decided": decided, "overridden": overridden,
            "override_rate": (overridden / decided) if decided else None,
        }

    def overrides_by_rule(self) -> dict[str, dict]:
        """Where reviewers disagree with the rules, grouped by the rule that fired."""
        out: dict[str, dict] = {}
        for s in self.state().values():
            if s["decision"] == PENDING or not s["receipt"]:
                continue
            rule = s["receipt"]["rule"]["check"] or "unknown"
            r = out.setdefault(rule, {"decided": 0, "overridden": 0, "reasons": {}})
            r["decided"] += 1
            if s["decision"] in OVERRIDES:
                r["overridden"] += 1
                r["reasons"][s["reason_code"]] = r["reasons"].get(s["reason_code"], 0) + 1
        return out
