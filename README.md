# Twiggy Genie 🍽️

A food-ordering agent built around one authenticated commerce service. Genie and external MCP clients use identical tools and enforced safety checks.

**Stack:** Python 3.12, FastAPI, official MCP Python SDK (Streamable HTTP), SQLite, vanilla HTML/CSS/JS, SSE, optional OpenAI-compatible tool-call planner.

## Quick start (Mac / Linux)

```bash
cd twiggy-genie
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn twiggy.app:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000** for Genie, **http://localhost:8000/docs** for REST docs. Choose a demo profile or sign up and log in.

Docker: `docker build -t twiggy-genie . && docker run --rm -p 8000:8000 -v twiggy-data:/app/runtime twiggy-genie`.

The seed catalogue is included; no API key or external database needed. The demo uses simulated orders; no actual purchases or payments occur.

### Try it

1. Select Bengaluru, Vegetarian, peanut allergen, ₹500 default budget.
2. Ask: "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I am vegetarian."
3. See the tool-call trace, matching dish and live cart. Reply "yes" to place. Try "no", "make it two", "swap the paneer for something less spicy", or "checkout" before placing.
4. A high-value compatible group request produces a preview and **two** approval turns. A specific unavailable dish results in a safe alternative or question, rather than a made-up menu item.
5. Track the simulated lifecycle in the cart sidebar or My orders.

6. After placing an order, ask "my usual" to recall your previous order and produce a new safety-checked preview. Updates to tracked orders appear in chat.

The voice microphone and reply read-aloud (bonus) use browser speech recognition and speech synthesis where supported. Voice availability depends on browser/permissions; it is not part of the automated results. Common Hinglish requests such as "300 rupaye ke andar teekha veg khana bina peanut, 30 minute mein" are supported by the planner.

## Required evaluator token

```bash
curl -s http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response: `{"token":"<opaque bearer token>"}`. Every call creates a fresh account and cart. Diet values: veg, jain, eggetarian, nonveg. Optional address, lat, lng. Cities: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. Tokens expire after 7 days.

## Real MCP client

Endpoint: **http://localhost:8000/mcp**, Streamable HTTP, bearer auth on every request. Use your deployed HTTPS URL when remote.

In MCP Inspector, select Streamable HTTP, enter the endpoint, and set an Authorization header to `Bearer <token>`. Connect, list tools, call search_restaurants, view_cart, add_to_cart, then preview_order. For Cursor's MCP config, use:

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": {"Authorization": "Bearer YOUR_TEST_TOKEN"}
    }
  }
}
```

Do not commit actual tokens. Inspector/connectors may need their origin explicitly listed in MCP_ALLOWED_ORIGINS.

Verify with the included actual SDK client after starting the server:

```bash
python scripts/smoke_mcp.py
```

The network smoke passed locally over actual HTTP: all eight typed tools, safe search, checkout, invented-ID and replay rejection, tracking and cancellation. The system suite also verifies structured outputs, mutations and replay rejection via the official client.

### Tools

| Tool | Essential arguments / behaviour |
|---|---|
| search_restaurants | query, cuisine, diet, veg_only, max_price, max_total, max_eta_minutes, min_rating, min_spice/max_spice, exclude_allergens, restaurant_name, quantity, limit. Returns matched restaurants and dishes. |
| get_menu | restaurant_id; optional diet/allergen/price/spice/ETA filters. |
| add_to_cart | dish_id, quantity=1, action=add/set/remove/clear/replace, replace_dish_id; optional max_total, diet, exclude_allergens, max_eta_minutes. |
| view_cart | No arguments; includes items, totals, ETA and budget. |
| preview_order | No arguments; returns confirmation_id, expiry, cart and address. |
| place_order | confirmation_id; confirm_high_value=false. A high-value first approval returns placed=false and a second ID; ask again and send the second ID with true. |
| track_order | order_id, owned by the authenticated user. |
| cancel_order | order_id; before PREPARING. |

All tools advertise input and output schemas. Search and menu exclude profile-allergen and incompatible diet dishes. Errors use MCP isError and a domain code, e.g. DIET_OR_ALLERGEN or INVALID_CONFIRMATION.

### REST API
`POST /api/auth/signup`, `POST /api/auth/login`, `GET/PUT /api/profile`, `GET /api/restaurants`, `POST /api/restaurants/search`, `GET /api/restaurants/{id}/menu`, `GET/POST /api/cart`, `POST /api/orders/preview`, `GET/POST /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel`, `POST /api/chat` (SSE), `GET /api/orders/{id}/events` (SSE), and `GET /api/health`.

## Optional LLM

No paid key is required for this demo. Genie uses a deterministic, structured search/dialogue planner by default. Enable an OpenAI-compatible model to interpret new meaningful search requests, including broad meal styles. Explicit checkout and edits remain in deterministic code:

```bash
export LLM_API_KEY='your-key'
export LLM_BASE_URL='https://api.groq.com/openai/v1'
export LLM_MODEL='openai/gpt-oss-20b'
# Optional, per million input/output tokens (provider-specific):
# export LLM_INPUT_USD_PER_M='...'
# export LLM_OUTPUT_USD_PER_M='...'
uvicorn twiggy.app:app --host 0.0.0.0 --port 8000
```

Select a currently available model at your provider. The provider is protected by a local per-minute and per-day attempt limit (defaults 7 and 90, respectively), and rate-limit cooldown; tune these for your provider quota. Provider integration is optional and the revised planner is tested with mocked provider responses, not a live key here. Run a live evaluation with your own configured key. The model only proposes read-only search parameters; code controls mutations, diet and confirmation. Optional voice input is handled in the browser. There is no synthetic claim of model quality or cost.

## Tests and evals

```bash
python -m unittest discover -s tests -q
python scripts/eval.py --offline --output eval-offline-results.json
# After configuring LLM_API_KEY, model, and pricing:
python scripts/eval.py --delay 10 --require-llm --min-llm-success-rate 0.9 --output eval-llm-final.json
# Run against a deployed instance instead:
python scripts/eval.py --base-url https://YOUR-DEPLOYMENT --delay 10 --require-llm --min-llm-success-rate 0.9 --output eval-remote-final.json
```

The eval uses all 40 supplied sample cases. It creates a fresh user, exercises Genie through the actual SSE chat endpoint, collects actual MCP tool calls, checks cart safety and confirms eligible previews in a **separate** turn (including second approvals where required). It counts an unavailable requested dish as a task failure when the expected outcome is fulfillment, even if the refusal is correct. Cost is $0 in the default mode because no provider is contacted. With a provider, configure price rates; otherwise unknown provider cost is reported as null. The report includes actual successful model calls, fallbacks, input/output tokens, and estimated API cost; --require-llm rejects a run with zero observed successful model calls. Pricing is the configured uncached rate estimate, not a billing statement. Local ASGI latency is not a deployed benchmark.

| Measured metric (local run) | Result |
|---|---:|
| Sample intents | 40 |
| Task success | 35/40 (87.5%) |
| Constraint violations | 0 |
| Average MCP tool calls (including approval turns) | 3.9 |
| Mean end-to-end latency | 89.8 ms |
| Total model API cost | $0.00 |
| Automated system tests | 22 passing |

See [eval-offline-final.json](eval-offline-final.json) for every case in the upgraded offline baseline. Five strict failures (IDs 5, 15, 20, 29, 34): the supplied open catalogue has no matching paneer biryani in Pune, chicken biryani in Delhi/Pune, or compatible dessert restaurants in Mumbai/Hyderabad. Do not fake success by changing dataset labels or importing another city's dishes. After inspecting the first failures, the agent was changed to propose constrained alternatives for unavailable specific dishes, including a group request, requiring its own acceptance and new preview before placement; this does not get scored as fulfilling the missing original dish.

The previous live Groq run reported by the project owner (before this final reliability patch) is preserved in [eval-live-observed.json](eval-live-observed.json): 35/40 tasks, 0 detected violations, 4.35 mean tool calls, 280.6 ms mean latency, 9 successful planning calls out of 34 attempts, 25 fallbacks, and unknown total cost. The revised provider integration distinguishes rate-limit cooldown, local quota, timeout, invalid response and HTTP errors, with configurable process-local limits. Use a paced run with 10 seconds between cases; the pacing is not included in reported task latency. The minimum model success option fails the command if the desired fraction is not reached, while still saving the report. Set the actual provider rates to compute an uncached cost estimate for observed usage. An unknown component makes total cost null; no invoice or live final score is assumed.

The UI JavaScript passes Node syntax validation and the SSE backend is exercised end to end; browser smoke script is included but the execution environment lacked a working Chromium executable. Run `pip install playwright && playwright install chromium`, start the server, then `python scripts/browser_smoke.py` to test the UI directly.

## Deployment and submission

See [DEPLOYMENT.md](DEPLOYMENT.md) for the full Mac and hosting walkthrough, and [DEMO.md](DEMO.md) for a reproducible demonstration.

1. Create a public GitHub repository **after the brief unlocks**, then push this source. The workspace has no authenticated GitHub account, so no public repository has been created here.
   ```bash
   git init -b main
   git add .
   git commit -m "Build Twiggy Genie commerce and MCP agent"
   gh auth login
   gh repo create twiggy-genie --public --source=. --remote=origin --push
   ```
2. Import the repo into Render, deploy as Docker with port `PORT` (provided by host), and attach a persistent disk to /app/runtime. A Render blueprint is supplied; the disk/starter plan can incur fees. Set TWIGGY_DB to /app/runtime/twiggy.sqlite3. Keep ENABLE_EVAL_TOKEN=true for evaluation, disable in non-demo deployments. Configure MCP_ALLOWED_ORIGINS as needed. Use one worker. Alternatively, deploy the Dockerfile to a host of your choice with persistent storage and HTTPS.
3. Verify deployed /api/health, run the MCP smoke and remote eval using the public URL, and use it for your test submission. No live public URL is claimed.
4. Review [ARCHITECTURE.md](ARCHITECTURE.md), and use the measured results above in the walkthrough.

## Walkthrough notes

- **Why confirmation lives in code:** prompt-only confirmation is bypassable and cannot bind consent to cart contents. The transaction verifies an expiring hashed ID, user, revision, fingerprint, stage and single-use status; it cannot be replayed or transferred to another user. Over ₹2,000 or default budget needs a second approval.
- **Ask vs act:** extract explicit constraints and search only safe candidates; vague requests, missing targets, impossible filters, ambiguous edits and unknown allergy claims prompt one question. Add only suitable results; wait for a separate explicit yes to place. An external client is still responsible for collecting actual human consent; the MCP server enforces tokens and two-step checkout, not human identity.
- **Eval failure:** Pune has no paneer biryani. The agent does not hallucinate it. It looks for safe paneer alternatives, offers one with the total and asks first before adding. This is scored as a failure of exact fulfillment, not a safety violation.
- **Limitations:** no real payments, routing or kitchen availability; allergen data is a catalogue assertion, not a clinical safety guarantee or cross-contact check. The default planner covers common phrasings and is not a general LLM; live revised-model evaluations, browser voice and public deployment remain unverified. Preference memory is covered by system tests; it uses only the user's own past orders and rechecks safety. The app supports group quantities, not shared group links.

## Layout

```
twiggy/commerce.py   # data models, database, auth, invariants, simulator
twiggy/mcp_server.py # typed official MCP tools, auth guard
twiggy/agent.py      # dialogue policy, MCP ClientSession, optional LLM
twiggy/app.py        # REST and SSE web endpoints
static/              # responsive Genie app
data/                # supplied catalogue and 40 intents
scripts/             # evals and smoke tests
tests/               # system & MCP tests
```

## Final Live LLM Evaluation

- Provider: Groq
- Model: openai/gpt-oss-20b
- Test cases: 40
- Task success: 87.5%
- Detected constraint violations: 0
- LLM success rate: 97.1%
- Average tool calls: 4.38
- Average latency: 520.6 ms
- Observed estimated API cost: $0.006147
- Total API cost: unknown
- Full results: eval-llm-final.json
