"""MCP server: the tools an AI agent sees.

Who the agent acts for comes from the launch config, not from the model:
  REFUND_GUARD_MERCHANT  merchant account the agent works for
  REFUND_GUARD_SCOPES    comma list, e.g. "charges:read,refunds:write"
There is deliberately no "approve" tool. Approval happens outside the agent (approve.py).
"""

from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer

from .policy import Caller
from .service import RefundService

service = RefundService()
caller = Caller(
    merchant_id=os.environ.get("REFUND_GUARD_MERCHANT", "acct_peach_roofing"),
    scopes=frozenset(
        s.strip() for s in os.environ.get("REFUND_GUARD_SCOPES", "charges:read,refunds:write").split(",") if s.strip()
    ),
)

mcp = MCPServer(
    name="refund-guard",
    instructions=(
        "Payments support tools for one merchant. Amounts are in cents. "
        "Every refund is checked against policy before it runs: it may be refunded, "
        "denied, or held for human approval. Never retry a held or denied refund with a new key."
    ),
)


@mcp.tool()
def list_charges(limit: int = 20) -> list[dict]:
    """List this merchant's most recent charges (newest first)."""
    return service.list_charges(caller, limit)


@mcp.tool()
def get_charge(charge_id: str) -> dict:
    """Look up one charge by ID: amount, status, dispute flag and how much is already refunded."""
    charge = service.get_charge(caller, charge_id)
    return charge or {"error": "charge_not_found"}


@mcp.tool()
def request_refund(charge_id: str, amount_cents: int, reason: str, idempotency_key: str) -> dict:
    """Ask to refund part or all of a charge.

    reason: one of duplicate, requested_by_customer, service_not_provided.
    idempotency_key: a unique string for this refund. Reusing it returns the first result
    instead of refunding twice.
    Returns status refunded, pending_approval (a human must approve) or denied, with the rule.
    """
    return service.request_refund(caller, charge_id, amount_cents, reason, idempotency_key)


@mcp.tool()
def get_refund_status(request_id: str) -> dict:
    """Check a refund (re_...) or a pending approval (apr_...)."""
    return service.refund_status(caller, request_id) or {"error": "not_found"}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
