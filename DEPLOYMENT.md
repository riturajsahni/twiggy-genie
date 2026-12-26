# Deployment and submission

The application is ready to run as source. No public repository or hosted endpoint is claimed until you create and verify it. This is a simulated commerce demo; there are no real payments. Keep secrets out of Git.

## 1. Update the existing Mac installation

Download the final archive, stop the old server (Ctrl+C in its terminal), then:

```bash
cd ~/Downloads
unzip -o twiggy-genie-final.zip -d ~/Downloads
cd ~/Downloads/twiggy-genie
source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -q
python scripts/eval.py --offline --output eval-offline-local.json
```

The archive contains the source under twiggy-genie/, not your virtual environment, database, secrets or previous live report. Existing local files not in the archive are left alone.

## 2. Configure live Genie

Copy a newly generated Groq API key from the provider's dashboard. Do not paste it into chat, a shell command, a Git file, an issue, or a screenshot. In the same terminal, run:

```bash
export LLM_API_KEY="$(pbpaste)"
export LLM_BASE_URL="https://api.groq.com/openai/v1"
export LLM_MODEL="openai/gpt-oss-20b"
export LLM_MAX_REQUESTS_PER_MINUTE=7
export LLM_MAX_REQUESTS_PER_DAY=90
python -c 'import os; print("Key present:", bool(os.getenv("LLM_API_KEY")))'
```

Copy unrelated text afterward to clear the clipboard. Set the actual rate values from your provider in LLM_INPUT_USD_PER_M and LLM_OUTPUT_USD_PER_M if you want a dollar estimate. Keep a previously leaked key revoked. A model/key may have a separate quota; change model settings and the request limits to match your available allocation.

```bash
python scripts/eval.py --delay 10 --require-llm --min-llm-success-rate 0.9 --output eval-llm-final.json
```

The test runs all 40 cases with approximately 6.5 minutes of pacing. A lower success fraction causes the command to exit nonzero but retains the report. Review fallback_reasons. A provider that is exhausted or unavailable may still require waiting; never report the offline result as a live result.

```bash
uvicorn twiggy.app:app --host 0.0.0.0 --port 8001
```

Open http://localhost:8001 and check http://localhost:8001/api/health (llm_configured should be true). In another terminal, use the same venv:
```bash
cd ~/Downloads/twiggy-genie
source .venv/bin/activate
python scripts/smoke_mcp.py --base-url http://localhost:8001
```

## 3. Publish public GitHub repository

If the source is not already under Git, initialize it. Confirm that Git ignores runtime/, .venv/, .env and any other secret files. Do not commit tokens or your personal data.

```bash
cd ~/Downloads/twiggy-genie
git status
# Only if not already a git repo:
git init -b main
git add .
git status --short
git diff --cached --stat
git commit -m "Complete Twiggy Genie commerce MCP and agent"
# Mac only; if GitHub CLI is not installed:
brew install gh
gh auth login
gh repo create twiggy-genie --public --source=. --remote=origin --push
```

If the remote already exists, inspect git remote -v and push to the existing public repository instead; do not recreate the repository or overwrite its history. Confirm visibility and URL:
```bash
gh repo view --json url,visibility
```

The repository must have been created after the challenge brief unlocks. If GitHub CLI is unavailable, create a new empty public repository in the GitHub website after the unlock, copy its HTTPS URL and add it as origin, then push the main branch.

## 4. Host the backend + UI

A Dockerfile and Render blueprint are included. Sign in to Render, import your public repository, select the root Docker service and set the source branch. The blueprint uses a starter service and persistent disk (may incur charges); choose hosting and storage you approve. Deploy only one worker. The server listens on the host-provided PORT; health check is /api/health.

Required or useful variables:

| Variable | Value |
|---|---|
| ENABLE_EVAL_TOKEN | true for the competition |
| TWIGGY_DB | /app/runtime/twiggy.sqlite3 (mounted persistent disk) |
| LLM_API_KEY | Secure provider secret, configured in hosting dashboard only |
| LLM_BASE_URL | https://api.groq.com/openai/v1 |
| LLM_MODEL | openai/gpt-oss-20b |
| LLM_MAX_REQUESTS_PER_MINUTE | 7, or appropriate quota |
| LLM_MAX_REQUESTS_PER_DAY | 90, or appropriate quota |
| LLM_INPUT_USD_PER_M | Actual provider input rate, optional |
| LLM_OUTPUT_USD_PER_M | Actual provider output rate, optional |

Without a persistent disk, orders/accounts may be lost when the container restarts. For a demo free/ephemeral deployment you must disclose that limitation. Do not expose the eval-token endpoint to production users. Browser-origin allowlist can be extended with exact origins, not a blanket wildcard. The CLI network client sends bearer auth and no browser Origin header.

## 5. Verify your public URL

Replace YOUR-HOST with the real HTTPS host. Use an online external MCP client or the official SDK smoke test. Ensure curl and the SDK connect from outside your laptop.

```bash
curl -fsS https://YOUR-HOST/api/health
python scripts/smoke_mcp.py --base-url https://YOUR-HOST
python scripts/eval.py --base-url https://YOUR-HOST --delay 10 --require-llm --min-llm-success-rate 0.9 --output eval-remote-final.json
```

Add the *actual* final live numbers and link to the report in README.md; do not substitute guesses. Commit only synthetic eval cases/results, never API tokens. Submit the public GitHub URL, the live Genie URL and the live /mcp URL, with the eval-token procedure from README.md. Keep this deployment running and test availability before the walkthrough.
