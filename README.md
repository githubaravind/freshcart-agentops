# FreshCart AgentOps

An online grocery store, an **AI agent that turns GitHub issues into tested pull
requests**, and a **Grafana observability stack** that watches both the store
and the LLM. All of it runs locally with Docker.

The story it demonstrates:

1. Real traffic hits the store; Grafana shows an error spike on checkout.
2. You click from the error to its trace and log line, and file a GitHub issue.
3. The fixer agent picks up the issue, reads the code, reproduces the bug with
   a test, fixes it, runs the suite and opens a pull request.
4. CI goes green, you merge and redeploy, and the error rate in Grafana drops.
5. A second dashboard shows what the agent itself did: which LLM answered
   (free tier or Claude fallback), tokens, latency, cost and every tool call.

```mermaid
flowchart LR
  user[Shoppers / loadgen] --> store[FreshCart store<br/>FastAPI + Postgres]
  store -- OTLP --> col[OTel Collector]
  agent[Fixer agent] -- OTLP --> col
  col --> prom[Prometheus<br/>metrics]
  col --> loki[Loki<br/>logs]
  col --> tempo[Tempo<br/>traces]
  prom & loki & tempo --> graf[Grafana]
  gh[GitHub issues] --> agent
  agent -- branch + PR --> gh
  agent -- primary --> free[Free-tier LLM<br/>Gemini / Groq]
  agent -. fallback .-> claude[Claude API]
  gh -- Actions CI --> ci[pytest]
```

## Build plan

| Step | What gets built | Status |
|------|-----------------|--------|
| **1** | Grocery store (FastAPI, Postgres, web UI) with OpenTelemetry traces, metrics and logs; OTel Collector, Prometheus, Loki, Tempo and Grafana with a provisioned dashboard; load generator; tests; CI workflow | ✅ this commit |
| **2** | Push to GitHub, Actions CI, `agent-fix` label and the five demo issues | ✅ done |
| **3** | The fixer agent: LLM router (Gemini → Groq → Claude fallback), sandboxed tools, agent loop, branch + PR via the GitHub API, polling for `agent-fix` issues | ✅ this commit |
| **4** | LLM observability: OpenTelemetry spans for every run, model call and tool call, token / latency / fallback / rate-limit metrics, and an "AI agent" Grafana dashboard | ✅ this commit |
| **5** | Demo runbook and polish: a scripted 10-minute walkthrough for presenting to professionals, and a one-command reset so the demo can be repeated | ✅ this commit |

## Step 1 — run it

**You need:** Docker Desktop (Windows: WSL 2 backend, give it at least 4 GB RAM)
and Git. Python 3.12 is only needed if you want to run the tests outside Docker.

```powershell
cd "D:\Grocery store"
docker compose up -d --build          # first run pulls images; takes a few minutes
docker compose --profile load up -d   # optional: start simulated shoppers
docker compose ps                     # everything should be "running"/"healthy"
```

| Open | URL |
|------|-----|
| Store | http://localhost:8000 |
| Grafana (dashboard opens on the home page) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| API docs (Swagger) | http://localhost:8000/docs |

**Things to try**

- Add items, apply `SAVE10` or `FLAT50`, and place an order.
- Put **Alphonso Mangoes** in the cart and check out: you get an error toast
  with a trace ID. In Grafana, the 5xx stat turns red; open the trace in the
  *Failed traces* panel and use *Logs for this span* to jump to the stack trace.
- *Explore → Tempo* lets you search traces with TraceQL, e.g. `{status=error}` or `{span.cart.discount_code="SAVE10"}`.

**Stop / reset**

```powershell
docker compose --profile load down    # stop everything
docker compose --profile load down -v # stop and wipe database + metrics
```

## Step 2 — put it on GitHub

1. Create an **empty** repo at https://github.com/new (no README, no .gitignore).
2. Push the code (moves `setup\github` to `.github`, commits, pushes):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\step2-push.ps1 -RepoUrl https://github.com/YOUR-USERNAME/freshcart-agentops.git
   ```
3. Check the repo's **Actions** tab: the CI run should go green.
4. Create a fine-grained token (this repo only; Contents, Issues, Pull requests = read & write), then
   `Copy-Item .env.example .env` and fill in `GITHUB_TOKEN` and `GITHUB_REPO`.
5. Create the `agent-fix` label and the five demo issues:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\step2-create-issues.ps1
   ```

## Step 3 — the fixer agent

**What it does.** `python -m agent run --issue N` clones the repo into `agent-workspace/`, checks the
existing tests pass, then lets an LLM explore the code with a small set of tools, reproduce the bug with a
new test, fix it, and run the suite. The *runner* (not the model) then re-runs the whole suite, checks that
only `store/` changed, pushes a branch and opens a pull request that says `Fixes #N`, with the root cause,
the diff summary, test result, models used, tokens and fallbacks.

**Safety.** The agent has no shell, no network and no delete tool. It can read inside `store/`, write only
`store/app` and `store/tests` (never `conftest.py`), and run pytest. Issue text is treated as untrusted data.
If the suite fails, nothing outside `store/` is touched, or the agent changes no code, no PR is opened and
the issue gets a comment and the `agent-failed` label.

**Free-tier limits.** Free Gemini/Groq keys allow only a few requests per minute. If every provider is
rate-limited the agent waits (up to 4 minutes per call) instead of failing; a *daily* quota, a bad key or an
empty Claude balance is not waited for. If a configured model is retired for your key, the agent picks another
tool-capable one automatically; `python -m agent models` lists what each of your keys can use. If no model is
available at all the issue is left untouched on GitHub, so you can simply run it again later.

**Models.** Tried in the order of `LLM_PROVIDER_ORDER` (default `gemini,groq,anthropic`); providers without a
key are skipped. A rate limit (429) or error moves the *same conversation* to the next provider.

```powershell
cd "D:\Grocery store"
# 1. one-time: virtual environment + dependencies + tests + setup check
powershell -ExecutionPolicy Bypass -File scripts\step3-setup.ps1

# 2. look at what the agent would do, without pushing anything
.venv\Scripts\python -m agent run --issue 2 --dry-run

# 3. the real thing: opens a pull request
.venv\Scripts\python -m agent run --issue 2

# 4. demo mode: wait for the agent-fix label, then work automatically
.venv\Scripts\python -m agent watch
```

Each run writes `agent-workspace/runs/issue-N-<time>.json` (every model call, tool step, token count and
fallback). Step 4 sends the same information to Grafana live.

**Tests for the agent itself** (no network, no API keys): `.venv\Scripts\python -m pytest agent\tests`.
They include a full scripted run against a local git remote.

## Step 4 — watching the AI itself

The agent now reports on itself with OpenTelemetry, to the same collector as the store
(`AGENT_OTEL_ENDPOINT`, default `http://localhost:4318`, set it to `off` to disable). It is plain Python with no
extra packages: `agent/telemetry.py` speaks OTLP over HTTP + JSON. If the stack is not running the agent prints one
note and carries on.

```powershell
cd "D:\Grocery store"
docker compose up -d                       # picks up the new dashboard (restart grafana if it was already running)
.venv\Scripts\python -m agent check       # shows "telemetry: collector reachable"
.venv\Scripts\python -m agent run --issue 3
```

Open **http://localhost:3000** and choose the **FreshCart — AI agent** dashboard (also linked from the store one).

| Signal | What you get | Where |
|--------|--------------|-------|
| Traces | One trace per run: `agent.run` → `git.clone`, `tests.baseline`, `agent.loop` → `agent.step` → `chat <model>` and `execute_tool <name>`, then `verify.independent_tests`, `git.push`, `github.pull_request`. A failed provider attempt is its own red span. | Tempo, *Agent runs* panel |
| Metrics | `gen_ai_client_operation_duration_seconds` (every LLM call, failures carry `error_type`), `agent_llm_tokens_total`, `agent_llm_fallbacks_total`, `agent_rate_limit_wait_seconds_total`, `agent_tool_calls_total`, `agent_tool_duration_seconds`, `agent_test_runs_total`, `agent_runs_total`, `agent_run_duration_seconds` | Prometheus, dashboard |
| Logs | Fallbacks, failures, retries and the outcome of each run, linked to their trace | Loki, *Agent logs* panel |

Attribute names follow the OpenTelemetry GenAI conventions (`gen_ai.system`, `gen_ai.request.model`,
`gen_ai.usage.input_tokens`). No prompts, issue text, file contents or keys are recorded, and any key that
appears in an error message is replaced with `***` before sending.

Each agent run is its own series (label `instance`), so the stat panels add up the final total of every run
inside the time range you pick at the top right.

## Step 5: presenting it

`docs/DEMO_RUNBOOK.md` is the script: a pre-flight checklist, a timed 10-minute walkthrough (what to click, what to
say), backup plans for when a free-tier API is slow, and answers to the questions audiences ask.

To run the demo again for another audience:

```powershell
.venv\Scripts\python -m agent demo-reset --yes
```

It puts the five planted bugs back in `store/` (as a new commit on `main`), reopens issues 1-5, closes the agent's
pull requests and branches, and rebuilds the store. It refuses to run with uncommitted changes. See
`python -m agent demo-reset --help` for `--wipe-workspace`, `--no-docker` and `--issues`.

## Run the tests

```powershell
docker compose run --rm store pytest -v
```

or, with a local Python 3.12:

```powershell
cd store
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements.txt
pytest -v
```

The suite passes on purpose: the five planted bugs (see `docs/DEMO_BUGS.md`)
are exactly the cases the tests don't cover yet. Writing those tests is part of
the agent's job in Step 3.

## What is instrumented

| Signal | Source | Where to see it |
|--------|--------|-----------------|
| Traces | FastAPI and SQLAlchemy auto-instrumentation plus manual spans `cart.price`, `checkout.check_stock`, `checkout.reserve_stock`, `checkout.save_order` | Tempo, *Failed traces* panel |
| Metrics | `store_http_requests_total`, `store_http_request_duration_milliseconds` (RED), `store_orders_total`, `store_revenue_inr_total`, `store_checkout_failures_total{reason}`, `store_low_stock_events_total`, `store_cart_value_inr` | Prometheus, dashboard |
| Logs | Python `logging` exported over OTLP; every record carries `trace_id`/`span_id` | Loki, *Store error logs* panel |
| Service graph | Tempo metrics-generator → Prometheus remote-write | Explore → Tempo → Service graph |

## Project layout

```
docker-compose.yml           whole local stack
store/                       the grocery store (the agent will only be allowed to edit here)
  app/main.py                API routes, RED-metrics middleware, checkout flow
  app/pricing.py             discounts, delivery, GST (money in paise)
  app/inventory.py           stock checks
  app/catalog.py             seed products + search
  app/telemetry.py           OpenTelemetry setup and metric instruments
  app/static/                web UI (vanilla JS)
  tests/                     pytest suite run by CI
loadgen/                     simulated shoppers
observability/               collector, Prometheus, Loki, Tempo, Grafana provisioning + dashboards
scripts/build_store_dashboard.py   regenerates the store dashboard JSON
scripts/build_agent_dashboard.py   regenerates the AI agent dashboard JSON
scripts/step2-*.ps1          push to GitHub, create label + demo issues
scripts/step3-setup.ps1      venv + dependencies for the agent
agent/                       the fixer agent (llm.py router, tools.py sandbox, agent.py loop, runner.py PR flow,
                             telemetry.py OpenTelemetry for the agent itself, demo.py demo reset)
docs/DEMO_BUGS.md            presenter notes + issue texts for the demo
docs/DEMO_RUNBOOK.md         the timed 10-minute demo script
setup/github/                CI workflow + issue template; move to .github/ in Step 2:
                             Move-Item setup\github .github
.env.example                 keys for Steps 2–3 (copy to .env)
```

## Troubleshooting

- **Port already in use** (8000, 3000, 9090, 3100, 3200, 4317, 4318): stop
  the other program or change the left-hand port in `docker-compose.yml`.
- **Dashboard is empty**: start the load generator, wait about 30 seconds
  (metrics are exported every 10 s), and check `docker compose logs otel-collector`.
- **AI agent dashboard is empty**: run an issue first (`python -m agent run --issue 3`); the panels count agent
  runs. Then check `python -m agent check` says the collector is reachable, wait about 20 seconds, and look in
  Prometheus (http://localhost:9090) for `agent_runs_total`. If Grafana was already running before Step 4, run
  `docker compose restart grafana` so it loads the new dashboard file.
- **Agent runs / Failed LLM attempts tables are empty for an old run**: Tempo only finds traces from roughly the
  last 30 minutes when Grafana sends a time range. A fresh run always shows up; for older runs use the *Agent logs*
  panel (each run logs its outcome) or open the trace from Explore → Tempo with the trace ID.
- **Store keeps restarting**: `docker compose logs store`. Usually Postgres
  wasn't ready yet; it recovers on its own.
