"""Refund service: a small sample ledger with idempotency, approvals and an audit log.

State lives in one JSON file (data/state.json), seeded from seed_data/charges.json.
It stands in for a real payments API so the guardrails can be shown end to end
without touching real money.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .policy import Caller, Decision, PolicyConfig, evaluate

ROOT = Path(__file__).resolve().parent.parent
SEED_FILE = ROOT / "seed_data" / "charges.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class RefundService:
    def __init__(self, data_dir: Path | str | None = None, config: PolicyConfig | None = None):
        self.data_dir = Path(data_dir or os.environ.get("REFUND_GUARD_DATA_DIR") or ROOT / "data")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.data_dir / "state.json"
        self.audit_file = self.data_dir / "audit.jsonl"
        self.config = config or PolicyConfig()
        if not self.state_file.exists():
            self.reset()

    # ---------- storage ----------

    def reset(self) -> None:
        charges = json.loads(SEED_FILE.read_text())
        self._save({"charges": {c["id"]: c for c in charges}, "refunds": [], "approvals": {}, "idempotency": {}})

    def _load(self) -> dict:
        return json.loads(self.state_file.read_text())

    def _save(self, state: dict) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(self.state_file)

    def _audit(self, actor: str, action: str, **fields) -> None:
        entry = {"ts": _now().isoformat(timespec="seconds"), "actor": actor, "action": action, **fields}
        with self.audit_file.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    # ---------- reads ----------

    def get_charge(self, caller: Caller, charge_id: str) -> dict | None:
        if "charges:read" not in caller.scopes:
            raise PermissionError("missing scope charges:read")
        charge = self._load()["charges"].get(charge_id)
        if charge is None or charge["merchant_id"] != caller.merchant_id:
            return None
        return charge

    def list_charges(self, caller: Caller, limit: int = 20) -> list[dict]:
        if "charges:read" not in caller.scopes:
            raise PermissionError("missing scope charges:read")
        charges = [c for c in self._load()["charges"].values() if c["merchant_id"] == caller.merchant_id]
        return sorted(charges, key=lambda c: c["created"], reverse=True)[: max(1, min(limit, 100))]

    def refund_status(self, caller: Caller, request_id: str) -> dict | None:
        state = self._load()
        approval = state["approvals"].get(request_id)
        if approval and approval["merchant_id"] == caller.merchant_id:
            return approval
        for refund in state["refunds"]:
            if refund["id"] == request_id and refund["merchant_id"] == caller.merchant_id:
                return refund
        return None

    def _auto_refunded_today(self, state: dict, merchant_id: str) -> int:
        today = _now().date().isoformat()
        return sum(
            r["amount_cents"]
            for r in state["refunds"]
            if r["merchant_id"] == merchant_id and r["approved_by"] == "policy" and r["created"][:10] == today
        )

    # ---------- writes ----------

    def request_refund(
        self, caller: Caller, charge_id: str, amount_cents: int, reason: str, idempotency_key: str
    ) -> dict:
        """Agent entry point. Runs the refund, queues it for a human, or denies it."""
        if not idempotency_key or len(idempotency_key) > 100:
            return {"status": "denied", "rule": "missing_idempotency_key", "message": "Send a unique idempotency_key (max 100 chars)."}

        state = self._load()
        fingerprint = hashlib.sha256(
            json.dumps([caller.merchant_id, charge_id, amount_cents, reason]).encode()
        ).hexdigest()
        scoped_key = f"{caller.merchant_id}:{idempotency_key}"
        previous = state["idempotency"].get(scoped_key)
        if previous:
            if previous["fingerprint"] != fingerprint:
                self._audit("agent", "refund_request", charge_id=charge_id, amount_cents=amount_cents,
                            decision="deny", rule="idempotency_conflict", idempotency_key=idempotency_key)
                return {"status": "denied", "rule": "idempotency_conflict",
                        "message": "This idempotency_key was already used for a different refund."}
            self._audit("agent", "refund_request", charge_id=charge_id, amount_cents=amount_cents,
                        decision="replayed", rule="idempotent_replay", idempotency_key=idempotency_key)
            return {**previous["result"], "replayed": True}

        decision = evaluate(
            caller,
            state["charges"].get(charge_id),
            amount_cents,
            reason,
            self._auto_refunded_today(state, caller.merchant_id),
            self.config,
        )

        if decision.outcome == "allow":
            refund = self._execute(state, caller.merchant_id, charge_id, amount_cents, reason, approved_by="policy")
            result = {"status": "refunded", "refund_id": refund["id"], "amount_cents": amount_cents,
                      "rule": decision.rule, "message": decision.message}
        elif decision.outcome == "needs_approval":
            approval_id = "apr_" + uuid.uuid4().hex[:10]
            state["approvals"][approval_id] = {
                "id": approval_id, "merchant_id": caller.merchant_id, "charge_id": charge_id,
                "amount_cents": amount_cents, "reason": reason, "status": "pending",
                "rule": decision.rule, "created": _now().isoformat(timespec="seconds"),
            }
            result = {"status": "pending_approval", "approval_id": approval_id, "rule": decision.rule,
                      "message": decision.message + " Tell the user it is waiting for approval. Do not retry."}
        else:
            result = {"status": "denied", "rule": decision.rule, "message": decision.message}

        state["idempotency"][scoped_key] = {"fingerprint": fingerprint, "result": result}
        self._save(state)
        self._audit("agent", "refund_request", charge_id=charge_id, amount_cents=amount_cents,
                    decision=decision.outcome, rule=decision.rule, idempotency_key=idempotency_key)
        return result

    def decide_approval(self, approval_id: str, approve: bool, approver: str) -> dict:
        """Human entry point (approve.py). Agents never get a tool for this."""
        state = self._load()
        approval = state["approvals"].get(approval_id)
        if approval is None:
            raise KeyError(f"No approval {approval_id}")
        if approval["status"] != "pending":
            return approval

        if approve:
            # Re-check the hard rules: the charge may have been disputed or
            # partly refunded while the request waited.
            caller = Caller(approval["merchant_id"], frozenset({"refunds:write"}))
            decision: Decision = evaluate(
                caller, state["charges"].get(approval["charge_id"]), approval["amount_cents"],
                approval["reason"], 0, self.config, for_human_approval=True,
            )
            if decision.outcome != "allow":
                approval.update(status="blocked", rule=decision.rule, decided_by=approver)
            else:
                refund = self._execute(state, approval["merchant_id"], approval["charge_id"],
                                       approval["amount_cents"], approval["reason"], approved_by=approver)
                approval.update(status="refunded", refund_id=refund["id"], decided_by=approver)
        else:
            approval.update(status="rejected", decided_by=approver)

        approval["decided"] = _now().isoformat(timespec="seconds")
        self._save(state)
        self._audit(approver, "approval_decision", approval_id=approval_id, charge_id=approval["charge_id"],
                    amount_cents=approval["amount_cents"], decision=approval["status"])
        return approval

    def pending_approvals(self) -> list[dict]:
        return [a for a in self._load()["approvals"].values() if a["status"] == "pending"]

    def _execute(self, state: dict, merchant_id: str, charge_id: str, amount_cents: int, reason: str,
                 approved_by: str) -> dict:
        charge = state["charges"][charge_id]
        charge["refunded_cents"] = charge.get("refunded_cents", 0) + amount_cents
        refund = {
            "id": "re_" + uuid.uuid4().hex[:10], "merchant_id": merchant_id, "charge_id": charge_id,
            "amount_cents": amount_cents, "reason": reason, "approved_by": approved_by,
            "status": "refunded", "created": _now().isoformat(timespec="seconds"),
        }
        state["refunds"].append(refund)
        return refund
