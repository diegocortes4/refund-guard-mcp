"""Human approval queue. Run by a person, never exposed to the agent.

  python approve.py                 list pending approvals
  python approve.py apr_123 yes     approve (re-checks policy first)
  python approve.py apr_123 no      reject
"""

import getpass
import json
import sys

from refund_guard.service import RefundService


def main() -> None:
    service = RefundService()
    if len(sys.argv) == 1:
        pending = service.pending_approvals()
        if not pending:
            print("No pending approvals.")
        for a in pending:
            print(f"{a['id']}  {a['charge_id']}  ${a['amount_cents'] / 100:,.2f}  {a['reason']}  ({a['rule']})")
        return
    if len(sys.argv) != 3 or sys.argv[2] not in ("yes", "no"):
        sys.exit(__doc__)
    result = service.decide_approval(sys.argv[1], sys.argv[2] == "yes", approver=getpass.getuser())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
