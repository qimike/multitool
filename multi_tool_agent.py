"""
Exercise 1 — Multi-Tool Agent with Escalation Logic
====================================================

Demonstrates, on the Anthropic Messages API:
  Step 1: 3-4 MCP-style tools with detailed, disambiguating descriptions
          (issue_refund vs reverse_authorization are deliberately similar).
  Step 2: an agentic loop that branches on stop_reason ("tool_use" / "end_turn").
  Step 3: structured error responses (errorCategory transient/validation/permission,
          isRetryable, human-readable description) with type-appropriate handling
          (retry transient automatically, surface validation/permission to the user).
  Step 4: a programmatic pre-tool hook enforcing a business rule (refunds over a
          threshold are blocked and redirected to an escalation workflow).
  Step 5: multi-concern requests decomposed, handled, and synthesized into one reply.

Run:
    pip install anthropic python-dotenv
    # put ANTHROPIC_API_KEY=sk-ant-... in a .env file beside this script
    python multi_tool_agent.py
"""

import json
import time
import uuid

from dotenv import load_dotenv
from anthropic import Anthropic

load_dotenv()                        # load ANTHROPIC_API_KEY (and friends) from a local .env
client = Anthropic()                 # reads ANTHROPIC_API_KEY from the environment
MODEL = "claude-sonnet-4-5"          # set to any current model id
MAX_TOOL_ITERATIONS = 12
MAX_RETRIES = 2                      # automatic retries for transient/retryable errors
ESCALATION_THRESHOLD = 1000.00      # business rule: refunds above this need human approval
SIMULATE_TRANSIENT = True           # demo: first attempt of each refund fails transiently
VERBOSE_TOOLS = True

# ---------------------------------------------------------------------------
# Simulated backend state
# ---------------------------------------------------------------------------
ACCOUNTS = {
    "ACC-001": {"status": "active", "balance": 5230.50, "currency": "USD"},
    "ACC-002": {"status": "frozen", "balance": 100.00, "currency": "USD"},
}
# 'settled' transactions are refundable; 'pending' authorizations are reversible.
TRANSACTIONS = {
    "TXN-1001": {"account": "ACC-001", "amount": 49.99, "state": "settled"},
    "TXN-1003": {"account": "ACC-001", "amount": 1500.00, "state": "settled"},
    "AUTH-2001": {"account": "ACC-001", "amount": 80.00, "state": "pending"},
}

_transient_seen: set[str] = set()    # tracks which ops have already shown their one transient blip


# ---------------------------------------------------------------------------
# Step 3: structured result helpers
# ---------------------------------------------------------------------------
def ok_result(**data) -> dict:
    return {"ok": True, **data}


def error_result(category: str, message: str, retryable: bool) -> dict:
    """category: 'transient' | 'validation' | 'permission'"""
    return {
        "ok": False,
        "errorCategory": category,
        "isRetryable": retryable,
        "description": message,
    }


def _maybe_transient(op_key: str) -> dict | None:
    """Deterministic demo of a transient fault: fails the FIRST time an op runs, then succeeds."""
    if SIMULATE_TRANSIENT and op_key not in _transient_seen:
        _transient_seen.add(op_key)
        return error_result("transient", "Downstream payments service is warming up; retry shortly.", True)
    return None


# ---------------------------------------------------------------------------
# Tool implementations (the "backends")
# ---------------------------------------------------------------------------
def _get_account_summary(account_id: str) -> dict:
    acct = ACCOUNTS.get(account_id)
    if not acct:
        return error_result("validation", f"No account found with id '{account_id}'.", False)
    return ok_result(account_id=account_id, status=acct["status"],
                     balance=acct["balance"], currency=acct["currency"])


def _issue_refund(transaction_id: str, amount: float) -> dict:
    t = _maybe_transient(f"refund:{transaction_id}")
    if t:
        return t
    txn = TRANSACTIONS.get(transaction_id)
    if not txn:
        return error_result("validation", f"Transaction '{transaction_id}' not found.", False)
    if txn["state"] != "settled":
        return error_result(
            "validation",
            f"'{transaction_id}' is '{txn['state']}', not settled. "
            "Use reverse_authorization for pending authorizations.", False)
    if float(amount) > txn["amount"]:
        return error_result(
            "validation",
            f"Refund amount {amount} exceeds the original charge {txn['amount']}.", False)
    if ACCOUNTS[txn["account"]]["status"] == "frozen":
        return error_result("permission", "Account is frozen; refunds are not permitted.", False)
    return ok_result(refund_id=f"RF-{uuid.uuid4().hex[:8]}",
                     transaction_id=transaction_id, refunded=float(amount))


def _reverse_authorization(authorization_id: str) -> dict:
    t = _maybe_transient(f"reverse:{authorization_id}")
    if t:
        return t
    auth = TRANSACTIONS.get(authorization_id)
    if not auth:
        return error_result("validation", f"Authorization '{authorization_id}' not found.", False)
    if auth["state"] != "pending":
        return error_result(
            "validation",
            f"'{authorization_id}' is '{auth['state']}', not a pending authorization. "
            "Use issue_refund for settled transactions.", False)
    return ok_result(reversal_id=f"RV-{uuid.uuid4().hex[:8]}",
                     authorization_id=authorization_id, released=auth["amount"])


def _escalate_to_human(reason: str, details: str = "") -> dict:
    ticket = f"ESC-{uuid.uuid4().hex[:6].upper()}"
    return ok_result(ticket_id=ticket, status="queued", reason=reason, details=details,
                     message=f"Escalated to a human specialist. Ticket {ticket}.")


TOOL_IMPLS = {
    "get_account_summary": _get_account_summary,
    "issue_refund": _issue_refund,
    "reverse_authorization": _reverse_authorization,
    "escalate_to_human": _escalate_to_human,
}


# ---------------------------------------------------------------------------
# Step 1: tool schemas with careful, disambiguating descriptions
# ---------------------------------------------------------------------------
TOOLS = [
    {
        "name": "get_account_summary",
        "description": (
            "READ-ONLY. Retrieve an account's current status and available balance. "
            "Use ONLY to look up information; this tool never moves money. "
            "Input: account_id (e.g. 'ACC-001'). Does not accept transaction or authorization ids."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "description": "Account id, e.g. 'ACC-001'."}
            },
            "required": ["account_id"],
        },
    },
    {
        # Similar tool #1 — money back on a SETTLED charge.
        "name": "issue_refund",
        "description": (
            "Return money for a transaction that has ALREADY SETTLED (state = 'settled'). "
            "Money has already left the account, so this creates a NEW credit back to the customer. "
            "Use for completed/posted charges the customer wants reversed. "
            "Do NOT use for pending authorizations that have not settled — use reverse_authorization. "
            "Inputs: transaction_id (e.g. 'TXN-1001') and amount (must be <= the original charge)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "transaction_id": {"type": "string", "description": "Id of a SETTLED transaction, e.g. 'TXN-1001'."},
                "amount": {"type": "number", "description": "Amount to refund; must not exceed the original charge."},
            },
            "required": ["transaction_id", "amount"],
        },
    },
    {
        # Similar tool #2 — voiding a PENDING hold (no money has moved).
        "name": "reverse_authorization",
        "description": (
            "Cancel a PENDING authorization (state = 'pending') that has NOT settled, releasing the hold. "
            "No money has actually moved, so this voids the hold rather than creating a credit. "
            "Use for not-yet-posted holds. Do NOT use for charges that already settled — use issue_refund. "
            "No amount is needed; the full hold is released. Input: authorization_id (e.g. 'AUTH-2001')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "authorization_id": {"type": "string", "description": "Id of a PENDING authorization, e.g. 'AUTH-2001'."}
            },
            "required": ["authorization_id"],
        },
    },
    {
        "name": "escalate_to_human",
        "description": (
            "Create an escalation ticket for a human specialist. Use when an operation is blocked by "
            "policy, requires manual approval, or cannot be completed by the available tools. "
            "Inputs: reason (short category) and details (free-text context)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Short reason/category for escalation."},
                "details": {"type": "string", "description": "Context for the human specialist."},
            },
            "required": ["reason"],
        },
    },
]


# ---------------------------------------------------------------------------
# Step 4: programmatic pre-tool hook (business-rule enforcement + escalation)
# ---------------------------------------------------------------------------
def pre_tool_use_hook(tool_name: str, tool_input: dict) -> dict | None:
    """Returns None to ALLOW the tool, or a result dict to BLOCK it and redirect to escalation."""
    if tool_name == "issue_refund":
        amount = float(tool_input.get("amount", 0) or 0)
        if amount > ESCALATION_THRESHOLD:
            ticket = _escalate_to_human(
                reason="refund_over_threshold",
                details=(f"Refund of {amount} on {tool_input.get('transaction_id')} "
                         f"exceeds the auto-approval limit of {ESCALATION_THRESHOLD}."),
            )
            return {
                "ok": False,
                "blocked": True,                 # policy outcome, not a failure
                "errorCategory": "permission",
                "isRetryable": False,
                "escalation_ticket": ticket["ticket_id"],
                "description": (
                    f"Refunds above {ESCALATION_THRESHOLD} require human approval. This request was "
                    f"routed to an escalation specialist (ticket {ticket['ticket_id']}). Do not retry; "
                    "tell the customer it is under review and will be handled by a specialist."
                ),
            }
    return None


# ---------------------------------------------------------------------------
# Tool executor: hook -> run -> retry transient errors
# ---------------------------------------------------------------------------
def execute_tool(tool_name: str, tool_input: dict) -> dict:
    blocked = pre_tool_use_hook(tool_name, tool_input)
    if blocked is not None:
        return blocked

    impl = TOOL_IMPLS.get(tool_name)
    if impl is None:
        return error_result("validation", f"Unknown tool '{tool_name}'.", False)

    attempt = 0
    while True:
        try:
            result = impl(**tool_input)
        except TypeError as e:
            return error_result("validation", f"Bad input for {tool_name}: {e}", False)

        if result.get("ok") or not result.get("isRetryable"):
            return result

        attempt += 1
        if attempt > MAX_RETRIES:
            result = dict(result)
            result["description"] += " (automatic retries exhausted)"
            return result
        if VERBOSE_TOOLS:
            print(f"     transient error -> auto-retry {attempt}/{MAX_RETRIES}")
        time.sleep(0.2 * attempt)   # simple backoff


# ---------------------------------------------------------------------------
# Step 2 + 5: the agentic loop (stop_reason branching) and synthesis
# ---------------------------------------------------------------------------
SYSTEM = (
    "You are a banking support agent. Decompose multi-part requests and address EVERY concern. "
    "Pick tools carefully: issue_refund is for SETTLED transactions (ids like 'TXN-...'); "
    "reverse_authorization is for PENDING authorizations (ids like 'AUTH-...'). "
    "Transient/retryable errors are retried for you automatically — if one still fails after retries, "
    "say the system is temporarily unavailable. Validation or permission errors are NOT retryable: "
    "explain them plainly to the customer. If an operation is escalated, tell the customer it is under "
    "human review and give the ticket id. Finish with ONE unified response covering all concerns."
)


def run_agent(user_message: str, verbose: bool = True) -> str:
    messages = [{"role": "user", "content": user_message}]

    for _ in range(MAX_TOOL_ITERATIONS):
        resp = client.messages.create(
            model=MODEL, max_tokens=1500, system=SYSTEM, tools=TOOLS, messages=messages,
        )
        messages.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason == "tool_use":
            tool_results = []
            for block in resp.content:
                if block.type == "tool_use":
                    if verbose:
                        print(f"  -> {block.name}({json.dumps(block.input)})")
                    result = execute_tool(block.name, block.input)
                    if verbose:
                        print(f"     result: {json.dumps(result)}")
                    # escalation (blocked) is a policy outcome, not an error
                    is_error = (not result.get("ok", False)) and (not result.get("blocked", False))
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result),
                        "is_error": is_error,
                    })
            messages.append({"role": "user", "content": tool_results})
            continue   # loop so the model sees the results

        if resp.stop_reason == "end_turn":
            return "".join(b.text for b in resp.content if b.type == "text")

        # max_tokens, stop_sequence, etc.
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        return text or f"(stopped: {resp.stop_reason})"

    return "(stopped: reached max tool iterations)"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    tests = [
        ("Multi-concern + escalation + transient retry",
         "Three things please: (1) what is the balance on account ACC-001? "
         "(2) refund the $49.99 charge on TXN-1001, and "
         "(3) refund the $1500 purchase on TXN-1003."),

        ("Tool disambiguation (pending vs settled)",
         "I'd like a refund for AUTH-2001 please."),

        ("Validation error (non-retryable, explain to user)",
         "Please refund $5000 on TXN-1001."),
    ]

    for name, msg in tests:
        print("\n" + "=" * 74)
        print(f"TEST: {name}")
        print(f"USER: {msg}\n")
        answer = run_agent(msg)
        print("\nAGENT FINAL RESPONSE:\n" + answer)
