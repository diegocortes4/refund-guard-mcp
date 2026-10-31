import pytest

from refund_guard.policy import Caller
from refund_guard.service import RefundService

AGENT = Caller("acct_peach_roofing", frozenset({"charges:read", "refunds:write"}))
READ_ONLY = Caller("acct_peach_roofing", frozenset({"charges:read"}))
OTHER_MERCHANT = Caller("acct_midtown_hvac", frozenset({"charges:read", "refunds:write"}))


@pytest.fixture
def svc(tmp_path):
    return RefundService(data_dir=tmp_path)


def refund(svc, charge_id, amount, key, reason="duplicate", caller=AGENT):
    return svc.request_refund(caller, charge_id, amount, reason, key)


def test_small_refund_runs_automatically(svc):
    r = refund(svc, "ch_1002", 8900, "k1")
    assert r["status"] == "refunded"
    assert svc.get_charge(AGENT, "ch_1002")["refunded_cents"] == 8900


def test_same_key_never_refunds_twice(svc):
    first = refund(svc, "ch_1002", 8900, "k1")
    again = refund(svc, "ch_1002", 8900, "k1")
    assert again["replayed"] is True
    assert again["refund_id"] == first["refund_id"]
    assert svc.get_charge(AGENT, "ch_1002")["refunded_cents"] == 8900


def test_same_key_different_refund_is_rejected(svc):
    refund(svc, "ch_1002", 5000, "k1")
    r = refund(svc, "ch_1002", 3000, "k1")
    assert r["rule"] == "idempotency_conflict"


def test_large_refund_waits_for_a_human(svc):
    r = refund(svc, "ch_1003", 150000, "k1", reason="service_not_provided")
    assert r["status"] == "pending_approval"
    assert svc.get_charge(AGENT, "ch_1003")["refunded_cents"] == 0


def test_human_approval_executes_it(svc):
    r = refund(svc, "ch_1003", 150000, "k1", reason="service_not_provided")
    decided = svc.decide_approval(r["approval_id"], approve=True, approver="owner")
    assert decided["status"] == "refunded"
    assert svc.get_charge(AGENT, "ch_1003")["refunded_cents"] == 150000


def test_approval_rechecks_policy_if_charge_got_disputed(svc):
    r = refund(svc, "ch_1003", 150000, "k1", reason="service_not_provided")
    state = svc._load()
    state["charges"]["ch_1003"]["disputed"] = True  # dispute opened while it waited
    svc._save(state)
    decided = svc.decide_approval(r["approval_id"], approve=True, approver="owner")
    assert decided["status"] == "blocked"
    assert decided["rule"] == "charge_disputed"


def test_disputed_charge_is_denied(svc):
    assert refund(svc, "ch_1004", 1000, "k1")["rule"] == "charge_disputed"


def test_failed_charge_is_denied(svc):
    assert refund(svc, "ch_1005", 1000, "k1")["rule"] == "charge_not_refundable"


def test_cannot_refund_more_than_was_paid(svc):
    refund(svc, "ch_1002", 8000, "k1")
    assert refund(svc, "ch_1002", 1000, "k2")["rule"] == "exceeds_refundable"


def test_daily_auto_limit_sends_the_rest_to_a_human(svc):
    assert refund(svc, "ch_1001", 10000, "k1")["status"] == "refunded"
    assert refund(svc, "ch_1001", 10000, "k2")["status"] == "refunded"
    assert refund(svc, "ch_1006", 9000, "k3")["status"] == "refunded"  # $290 auto today
    r = refund(svc, "ch_1006", 2000, "k4")  # would make $310
    assert r["status"] == "pending_approval"
    assert r["rule"] == "over_daily_limit"


def test_other_merchants_charges_look_like_they_dont_exist(svc):
    assert refund(svc, "ch_1002", 100, "k1", caller=OTHER_MERCHANT)["rule"] == "charge_not_found"
    assert svc.get_charge(OTHER_MERCHANT, "ch_1002") is None


def test_read_only_caller_cannot_refund(svc):
    assert refund(svc, "ch_1002", 100, "k1", caller=READ_ONLY)["rule"] == "missing_scope"


def test_unknown_reason_is_denied(svc):
    assert refund(svc, "ch_1002", 100, "k1", reason="because")["rule"] == "invalid_reason"


def test_every_attempt_is_audited(svc):
    refund(svc, "ch_1002", 100, "k1")
    refund(svc, "ch_1004", 100, "k2")
    refund(svc, "ch_1002", 100, "k1")  # retry
    lines = svc.audit_file.read_text().strip().splitlines()
    assert len(lines) == 3
    assert '"charge_disputed"' in lines[1]
    assert '"replayed"' in lines[2]
