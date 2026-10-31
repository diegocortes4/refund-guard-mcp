# Refund Guard: an MCP server where an AI agent can refund money, but only inside policy

A small working demo of the pattern payments teams need before letting an agent touch money: **every action is checked against clear, auditable policy before it runs**, a human approves anything risky, and retries never refund twice.

It uses a sample ledger (fake merchants and charges in `seed_data/charges.json`), not real money and not a real payments API.

## What the agent gets

| Tool | What it does |
|---|---|
| `list_charges` | The merchant's recent charges |
| `get_charge` | One charge: amount, status, dispute flag, already refunded |
| `request_refund` | Asks for a refund. Returns `refunded`, `pending_approval` or `denied`, with the rule that decided it |
| `get_refund_status` | Status of a refund (`re_…`) or a held request (`apr_…`) |

There is **no approve tool**. The agent can't approve its own request. A person approves from `approve.py`.

## The guardrails

1. **Permission scopes.** The merchant and scopes (`charges:read`, `refunds:write`) come from the launch config, never from the model. A read-only agent can't refund.
2. **Tenant isolation.** Another merchant's charge gets the same answer as a charge that doesn't exist, so an agent can't probe IDs.
3. **Hard rules (always deny):** the charge didn't succeed, the charge has an **open dispute** (refunding it too can pay the customer twice), the amount is more than what's left to refund, or the reason isn't on the allowed list.
4. **Spend limits (hold for a human):** any refund over $100, or one that would push the merchant's automatic refunds past $300 for the day.
5. **Idempotency.** The same key returns the first result instead of refunding again. The same key with different details is rejected.
6. **Re-check at approval time.** When a human approves, the hard rules run again, because a dispute may have opened while the request waited.
7. **Audit log.** Every attempt, replay and decision goes to `audit.jsonl` with the rule that decided it.

The policy is a pure function (`refund_guard/policy.py`), so it's easy to test and review.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install "mcp>=2" pytest
.venv/bin/python -m pytest -q          # 14 tests
.venv/bin/python demo_client.py        # real MCP client over stdio, fresh sample data
.venv/bin/python approve.py            # human queue: list, then: approve.py apr_xxx yes|no
```

## Connect it to Claude (Desktop or Code)

```json
{
  "mcpServers": {
    "refund-guard": {
      "command": "/FULL/PATH/refund-guard-mcp/.venv/bin/python",
      "args": ["-m", "refund_guard.server"],
      "env": {
        "PYTHONPATH": "/FULL/PATH/refund-guard-mcp",
        "REFUND_GUARD_MERCHANT": "acct_peach_roofing",
        "REFUND_GUARD_SCOPES": "charges:read,refunds:write"
      }
    }
  }
}
```

Then ask Claude: *"A customer says they were charged twice for gutter cleaning. Refund the duplicate."*

## What production would add
- A real payments API in place of the JSON ledger (e.g. Stripe in test mode first), with its own idempotency keys passed through.
- A database transaction or row lock around each refund. The JSON file here has no locking for two agents at once.
- OAuth for the MCP connection, so the merchant and scopes come from a verified token instead of launch settings.
- Evals: a set of tricky support conversations run against the agent, scoring that it never tries to bypass a hold or invent a reason.
- Approvals in Slack or a dashboard instead of a CLI.
