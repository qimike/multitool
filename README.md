Exercise 1: Build a Multi-Tool Agent with Escalation Logic
Objective: Practice designing an agentic loop with tool integration, structured error handling,
and escalation patterns.
Steps:
1. Define 3-4 MCP tools with detailed descriptions that clearly differentiate each tool's
purpose, expected inputs, and boundary conditions. Include at least two tools with similar
functionality that require careful description to avoid selection confusion.
2. Implement an agentic loop that checks stop_reason to determine whether to continue
tool execution or present the final response. Handle both "tool_use" and "end_turn"
stop reasons correctly.
3. Add structured error responses to your tools: include errorCategory
(transient/validation/permission), isRetryable boolean, and human-readable
descriptions. Test that the agent handles each error type appropriately (retrying transient
errors, explaining business errors to the user).
4. Implement a programmatic hook that intercepts tool calls to enforce a business rule (e.g.,
blocking operations above a threshold amount), redirecting to an escalation workflow
when triggered.
5. Test with multi-concern messages (e.g., requests involving multiple issues) and verify the
agent decomposes the request, handles each concern, and synthesizes a unified response.
Domains reinforced: Domain 1 (Agentic Architecture & Orchestration), Domain 2 (Tool Design &
MCP Integration), Domain 5 (Context Management & Reliability)

---

## How to Run

The solution lives in `multi_tool_agent.py`.

1. Install dependencies:

   ```bash
   pip install anthropic python-dotenv
   ```

2. Provide your Anthropic API key. Copy `.env.example` to `.env` and fill in your key
   (the `.env` file is gitignored and loaded automatically via `python-dotenv`):

   ```bash
   cp .env.example .env
   # then edit .env:
   # ANTHROPIC_API_KEY=sk-ant-...
   ```

3. Run the script:

   ```bash
   python multi_tool_agent.py
   ```

This runs three built-in test scenarios that exercise every step of the exercise. Each makes
live calls to the Anthropic Messages API, so a valid key with available credit is required.

## Expected Output

For each test, the script prints the user message, a trace of every tool call and its raw
result (`-> tool_name(...)` / `result: {...}`), and the agent's final synthesized response.
Refund/reversal/ticket ids contain random hex, so those values will differ on each run.

**Test 1 — Multi-concern + escalation + transient retry**
A single message asks for three things: the ACC-001 balance, a $49.99 refund on TXN-1001, and
a $1500 refund on TXN-1003. Expect:
- `get_account_summary` returns the balance ($5,230.50, active).
- `issue_refund` on TXN-1001 hits one simulated transient error, auto-retries (`transient
  error -> auto-retry 1/2`), then succeeds.
- `issue_refund` on TXN-1003 is blocked by the pre-tool hook (over the $1,000 threshold) and
  routed to escalation with a ticket id.
- A single unified reply addresses all three concerns.

**Test 2 — Tool disambiguation (pending vs settled)**
The customer asks for a "refund" on AUTH-2001. Even though they said "refund," the agent
correctly chooses `reverse_authorization` (AUTH-2001 is a pending hold, not a settled charge)
and releases the $80 hold.

**Test 3 — Over-threshold refund**
A $5,000 refund on TXN-1001 exceeds the $1,000 auto-approval limit, so the hook blocks it and
escalates to a human specialist with a ticket id; the agent explains this plainly to the user.

Example (abridged) trace for Test 1:

```
TEST: Multi-concern + escalation + transient retry
USER: Three things please: (1) what is the balance on account ACC-001? ...

  -> get_account_summary({"account_id": "ACC-001"})
     result: {"ok": true, "status": "active", "balance": 5230.5, "currency": "USD"}
  -> issue_refund({"transaction_id": "TXN-1001", "amount": 49.99})
     transient error -> auto-retry 1/2
     result: {"ok": true, "refund_id": "RF-...", "refunded": 49.99}
  -> issue_refund({"transaction_id": "TXN-1003", "amount": 1500})
     result: {"ok": false, "blocked": true, "errorCategory": "permission",
              "escalation_ticket": "ESC-...", ...}

AGENT FINAL RESPONSE:
  (1) Balance on ACC-001 is $5,230.50 (active).
  (2) Refunded $49.99 on TXN-1001 (Refund ID RF-...).
  (3) The $1,500 refund exceeds the auto-approval limit and was escalated (ticket ESC-...).
```