"""End-to-end demo: launch the server over stdio like Claude would, and call its tools.

  python demo_client.py      (uses a fresh temporary data folder each run)
"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

HERE = Path(__file__).resolve().parent


def show(title, result):
    data = result.structured_content
    if data is None:
        texts = [getattr(c, "text", "") for c in result.content]
        data = json.loads(texts[0]) if len(texts) == 1 else texts
    print(f"\n> {title}\n{json.dumps(data, indent=2)}")


async def main() -> None:
    data_dir = tempfile.mkdtemp(prefix="refund-guard-")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "refund_guard.server"],
        cwd=str(HERE),
        env={"REFUND_GUARD_DATA_DIR": data_dir, "REFUND_GUARD_MERCHANT": "acct_peach_roofing"},
    )
    async with Client(params) as client:
        tools = await client.list_tools()
        print("Tools the agent sees:", [t.name for t in tools.tools])

        show("Duplicate charge, $89: refund it",
             await client.call_tool("request_refund", {"charge_id": "ch_1002", "amount_cents": 8900,
                                                       "reason": "duplicate", "idempotency_key": "demo-1"}))
        show("Same request again (network retry): no double refund",
             await client.call_tool("request_refund", {"charge_id": "ch_1002", "amount_cents": 8900,
                                                       "reason": "duplicate", "idempotency_key": "demo-1"}))
        show("$1,500 deposit refund: held for a human",
             await client.call_tool("request_refund", {"charge_id": "ch_1003", "amount_cents": 150000,
                                                       "reason": "service_not_provided", "idempotency_key": "demo-2"}))
        show("Charge with an open dispute: denied",
             await client.call_tool("request_refund", {"charge_id": "ch_1004", "amount_cents": 42000,
                                                       "reason": "requested_by_customer", "idempotency_key": "demo-3"}))
        show("Another merchant's charge: looks like it doesn't exist",
             await client.call_tool("request_refund", {"charge_id": "ch_2001", "amount_cents": 100,
                                                       "reason": "duplicate", "idempotency_key": "demo-4"}))

    print(f"\nAudit log: {data_dir}/audit.jsonl")
    print(Path(data_dir, "audit.jsonl").read_text())


if __name__ == "__main__":
    asyncio.run(main())
