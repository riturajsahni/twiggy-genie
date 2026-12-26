# Architecture

```mermaid
flowchart LR
  UI[Genie web UI] -->|SSE chat| AG[Dialogue policy]
  EXT[External MCP client] -->|Bearer + Streamable HTTP| MCP[Official MCP SDK /mcp]
  AG -->|Official ClientSession| MCP
  AG -. optional constrained search planner .-> LLM[OpenAI-compatible provider]
  MCP --> SVC[Commerce domain service]
  REST[REST API] --> SVC
  SVC --> DB[(SQLite: users sessions carts confirmations orders)]
  SVC --> CAT[Immutable seed catalog: 120 restaurants / 3000 dishes]
  SVC --> SIM[Clock-based order status]
  SIM -->|SSE| UI
```

## Data and isolation
The provided JSON files form the immutable catalogue (original IDs intact). SQLite holds accounts, scrypt password hashes with unique salts, SHA-256 hashes of random opaque session tokens, per-user carts, confirmation records, order snapshots, and Genie's per-user conversation state. All writes run in IMMEDIATE transactions. A unique user ID is derived from a validated bearer token for every REST and MCP operation, never supplied as a tool argument. SQL uses parameters. The token expires after seven days. No payment or delivery service is contacted.

## Safety as commerce invariants
* Profile diet and allergy restrictions apply to search, menu, add, replace, preview, and place. Jain requires both vegetarian and Jain-friendly. Unknown allergens fail closed. Additional cart restrictions only narrow the profile.
* Search ranks only structured catalogue values. Restaurant descriptions (including eight adversarial descriptions) are not returned to the agent or MCP client; names and IDs remain unchanged.
* Restaurant `is_open` is the dataset's authoritative demo availability flag. Orders cannot mix cities; multiple restaurants can be in a demo cart, with ETA equal to the slowest item.
* Distance is Haversine kilometres from profile coordinates (or city-centre fallback), estimated travel at 22 km/h, at least 5 minutes, plus dish preparation minutes. This is not GPS routing. Shipping and taxes are zero in this simulation; all displayed totals are item price × quantity.
* A normal cart uses the user's default budget. An explicit `max_total` changes the cap, and the cart is not allowed to exceed it. Any order above the default or ₹2,000 is subject to a distinct second approval. No silent relaxation of diet, allergy, cap or ETA.
* A cart edit (including quantity edits) increments revision in the same write transaction; changing profile clears the cart. Preview issues an unpredictable one-time ID (only its hash stored), bound to user, revision, items, cap and profile, expiring after 5 minutes. A second preview invalidates prior IDs. Place revalidates all invariants, checks ownership, fingerprint, expiry and use, consumes the ID and writes an immutable order atomically. For a high-cost cart the first confirmation can only mint a second ID; second call must give it and `confirm_high_value=true`. A malicious client can assert approval; MCP cannot cryptographically prove human assent; Genie independently verifies a separate affirmative user turn.
* Order status advances via deterministic elapsed time, not a process-local timer. Cancellation allowed only before PREPARING. Orders remain after process restarts.

## Agent policy
Genie uses the official SDK ClientSession against the same Streamable HTTP route. By default HTTP is transported through the application's ASGI interface so there is no need to expose a second private listener. Setting GENIE_MCP_URL makes Genie use a network URL. Streaming SSE exposes tool starts/results and incremental deterministic responses; confirmation secrets are omitted from traces.
The deterministic policy parses supported dish names, profiles, quantities, price, time, spice and allergens, asks one question for vague requests, and uses search→menu→add→preview. A separate affirmative turn places; unrelated text clears pending approval. High-value orders need a second affirmative turn. Edits use atomic replace or absolute quantity and a new preview. The model, if configured, proposes constrained search filters on new meaningful search turns. The model cannot increase the budget or silently choose a large quantity; its output is validated, explicit constraints remain authoritative, and subjective meal styles are resolved to actual dish families. Provider failure falls back to deterministic rules with explicit diagnostic codes. A process-local rolling attempt cap and rate-limit cooldown prevent repeated rate-limit errors; transient server errors can be retried once. The LLM is not required for safety. Model calls and fallbacks are recorded separately in the eval. It does not see catalogue descriptions, bearer IDs, or confirmation tokens, and does not decide whether to place an order. Preference recall reads only the authenticated user's past orders, revalidates the dish through MCP search/menu and generates a new preview. Voice input/output uses browser APIs under user control; tracking updates are streamed as the simulator advances. The offline parser is deliberately limited to supported language patterns; an unfamiliar intent may need clarification.
 
## Deployment boundary
This is a single-process reference implementation, intended for an interview demo. SQLite is durable on a mounted disk; use managed Postgres, distributed per-user dialogue coordination, token rotation/revocation, rate limits, TLS, and observability before production. Set ENABLE_EVAL_TOKEN=false outside an evaluation/demo deployment. Demo signup is intentionally unauthenticated per required test contract. Browser uses localStorage for a short-lived bearer (no third-party JS, DOM content escaped); production should prefer secure HttpOnly sessions. Do not deploy multiple workers against an ephemeral filesystem.
