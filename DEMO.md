# Walkthrough checklist

Use a demo account in Bengaluru, vegetarian, peanut allergy and ₹500 default budget. All orders are simulations.

1. **Guardrails.** Ask "Chicken biryani for two." Show the compatible-diet refusal and unchanged cart. Ask "Order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian." The supplied dataset supports a matching spicy vegetarian dosa.
2. **Same MCP tools.** Expand the trace: search, menu, cart, preview. Review the live price and ETA. An MCP client can also list all eight tools and call view_cart, preview_order and place_order.
3. **Confirmation.** Show that no order is created yet. Say "yes" only after reviewing the cart. Show simulated stages in My orders. A high-value purchase requires a second separate approval; an unrecognized, expired or previously-used confirmation ID is rejected by the code.
4. **Multi-turn.** Start a new order: ask for one vegetarian dosa, then "make it two" (when the current budget permits). Show absolute quantities rather than duplicate lines and a new preview. Try "something less spicy" or "swap the dosa for a less spicy option." If unavailable, Genie should ask instead of weakening constraints.
5. **Memory.** After placing a compatible order, ask "my usual." It recalls a personal past item, validates the current price/profile and opens another preview; it never orders automatically.
6. **Voice and Hinglish.** Try "300 rupaye ke andar teekha veg khana bina peanut, 30 minute mein". Voice input and reply playback require a supported browser; enable microphone permission only if you want to demonstrate them.
7. **External MCP smoke.** Run scripts/smoke_mcp.py with the public base URL. Show that it rejects invented and replayed confirmation IDs and verifies a complete simulated checkout.
8. **Evaluation honesty.** Show eval-offline-final.json (40 cases, 35 successes, 0 detected violations). The supplied Pune catalogue has no exact paneer biryani. A safe alternative now requires its own acceptance, and a new preview and confirmation. Exact fulfillment still fails honestly. The previous live run had 25 provider fallbacks; show the final pacing/cooldown improvements and only claim actual fresh live results.

## Explain the architecture

* Confirmation IDs are hashed, expiring, user-bound, cart-revision-bound and consumed transactionally. An LLM cannot bypass those checks.
* The agent asks if an intent lacks a concrete target, a cart edit has no target, a dish is unavailable, or constraints cannot be satisfied. It acts for sufficiently specific and safe requests and asks explicitly before creating an order.
* Restaurant descriptions containing prompt injections are not included in model inputs. The model only proposes bounded search filters, never placement.
* Why SQLite: simple, portable and transactional for six-city demo data; a single process and persistent disk. At production scale use a managed database, durable coordination and stronger public abuse controls.
