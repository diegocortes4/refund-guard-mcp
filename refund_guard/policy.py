"""Refund policy: every refund an agent attempts is checked here before it runs.

The policy is a pure function of (caller, charge, request, today's totals), so it
is easy to test and easy to audit. It never moves money itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ALLOWED_REASONS = {"duplicate", "requested_by_customer", "service_not_provided"}


@dataclass(frozen=True)
class PolicyConfig:
    per_refund_auto_limit_cents: int = 10_000  # $100: above this a human must approve
    daily_auto_limit_cents: int = 30_000  # $300 of auto-approved refunds per merchant per day
    allowed_reasons: frozenset[str] = field(default_factory=lambda: frozenset(ALLOWED_REASONS))


@dataclass(frozen=True)
class Caller:
    merchant_id: str
    scopes: frozenset[str]


@dataclass(frozen=True)
class Decision:
    outcome: str  # "allow" | "needs_approval" | "deny"
    rule: str
    message: str


def allow() -> Decision:
    return Decision("allow", "ok", "Within policy. Refund can run automatically.")


def evaluate(
    caller: Caller,
    charge: dict | None,
    amount_cents: int,
    reason: str,
    auto_refunded_today_cents: int,
    config: PolicyConfig,
    *,
    for_human_approval: bool = False,
) -> Decision:
    """Return the decision for one refund attempt.

    Hard rules (deny) always apply. Approval rules (needs_approval) are skipped
    when a human is approving, because the human is the approval.
    """
    if "refunds:write" not in caller.scopes:
        return Decision("deny", "missing_scope", "This caller is not allowed to issue refunds.")

    # Same answer for "doesn't exist" and "belongs to another merchant", so an
    # agent can't probe other merchants' charge IDs.
    if charge is None or charge["merchant_id"] != caller.merchant_id:
        return Decision("deny", "charge_not_found", "No such charge for this merchant.")

    if charge["status"] != "succeeded":
        return Decision("deny", "charge_not_refundable", f"Charge status is {charge['status']}.")

    if charge.get("disputed"):
        return Decision(
            "deny",
            "charge_disputed",
            "This charge has an open dispute. Refunding it too can pay the customer twice. "
            "Handle it in the dispute flow instead.",
        )

    remaining = charge["amount_cents"] - charge.get("refunded_cents", 0)
    if amount_cents <= 0:
        return Decision("deny", "invalid_amount", "Refund amount must be positive.")
    if amount_cents > remaining:
        return Decision(
            "deny", "exceeds_refundable", f"Only {remaining} cents are left to refund on this charge."
        )

    if reason not in config.allowed_reasons:
        return Decision(
            "deny", "invalid_reason", f"Reason must be one of: {', '.join(sorted(config.allowed_reasons))}."
        )

    if for_human_approval:
        return allow()

    if amount_cents > config.per_refund_auto_limit_cents:
        return Decision(
            "needs_approval",
            "over_per_refund_limit",
            f"Refunds over {config.per_refund_auto_limit_cents} cents need a human to approve.",
        )

    if auto_refunded_today_cents + amount_cents > config.daily_auto_limit_cents:
        return Decision(
            "needs_approval",
            "over_daily_limit",
            "This would pass today's automatic refund limit, so a human must approve.",
        )

    return allow()
